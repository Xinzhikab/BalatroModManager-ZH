//! 按需翻译：用户打开某个 mod 详情时，才把那段描述翻成中文。
//!
//! 设计取舍：
//! - 不做全量预翻。Thunderstore 有 240+ 个包且持续更新，预翻永远追不上，
//!   而且免费翻译接口有限流（实测 429）。
//! - 只翻用户真正点开的那一条，翻完落盘缓存，第二次打开直接读。
//! - 翻译失败时返回原文，绝不阻塞详情显示。

use std::collections::hash_map::DefaultHasher;
use std::hash::{Hash, Hasher};
use std::path::PathBuf;
use std::time::Duration;

/// 缓存目录：%APPDATA%/Balatro/zh_translate_cache/
fn cache_dir() -> Option<PathBuf> {
    dirs::config_dir().map(|d| d.join("Balatro").join("zh_translate_cache"))
}

fn cache_key(text: &str) -> String {
    let mut h = DefaultHasher::new();
    text.hash(&mut h);
    format!("{:016x}.txt", h.finish())
}

fn read_cache(text: &str) -> Option<String> {
    let dir = cache_dir()?;
    let path = dir.join(cache_key(text));
    std::fs::read_to_string(path).ok().filter(|s| !s.trim().is_empty())
}

fn write_cache(text: &str, zh: &str) {
    let Some(dir) = cache_dir() else { return };
    if std::fs::create_dir_all(&dir).is_err() {
        return;
    }
    let _ = std::fs::write(dir.join(cache_key(text)), zh);
}

/// Google 免费翻译接口。需要能访问 google（代理或直连）。
async fn call_google(client: &reqwest::Client, text: &str) -> Result<String, String> {
    let url = format!(
        "https://translate.googleapis.com/translate_a/single?client=gtx&sl=en&tl=zh-CN&dt=t&q={}",
        urlencoding::encode(text)
    );
    let resp = client
        .get(&url)
        .header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
        .timeout(Duration::from_secs(20))
        .send()
        .await
        .map_err(|e| format!("google request failed: {e}"))?;

    if !resp.status().is_success() {
        return Err(format!("google status {}", resp.status()));
    }

    let body: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| format!("google json failed: {e}"))?;

    // 返回结构：[[["译文","原文",...],...],...]
    let mut out = String::new();
    if let Some(segs) = body.get(0).and_then(|v| v.as_array()) {
        for seg in segs {
            if let Some(s) = seg.get(0).and_then(|v| v.as_str()) {
                out.push_str(s);
            }
        }
    }
    if out.trim().is_empty() {
        return Err("google returned empty".to_string());
    }
    Ok(out)
}

/// 把一段英文翻成中文。
///
/// 返回 (译文, 是否来自缓存)。翻译失败时返回原文，第二个值 false。
#[tauri::command]
pub async fn translate_text(text: String) -> Result<String, String> {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return Ok(text);
    }

    // 命中缓存直接返回
    if let Some(cached) = read_cache(trimmed) {
        return Ok(cached);
    }

    // 已经是中文就别翻了
    let cjk = trimmed.chars().filter(|c| ('\u{4e00}'..='\u{9fff}').contains(c)).count();
    if cjk * 3 > trimmed.chars().count() {
        return Ok(text.to_string());
    }

    let client = reqwest::Client::builder()
        .build()
        .map_err(|e| e.to_string())?;

    // 输入可能是 README 的 HTML。直接把标签喂给翻译接口会被打乱，
    // 所以先按标签切成「文本段」，只翻文本段，再把标签原样拼回去。
    let looks_html = trimmed.contains('<') && trimmed.contains('>');
    if looks_html {
        return translate_html(&client, trimmed).await;
    }

    // 保护专有名词：mod 名、框架名、卡牌术语。
    // 不保护的话 Google 会把 Joker 译成「小丑/鬼牌」、Mult 译成「乘法」、
    // Balatro 译成「巴拉特罗」，mod 名更是被拆得面目全非。
    let (masked, terms) = protect_terms(trimmed);

    match call_google(&client, &masked).await {
        Ok(zh) => {
            let restored = restore_terms(&zh, &terms);
            write_cache(trimmed, &restored);
            Ok(restored)
        }
        Err(e) => {
            log::warn!("translate_text failed: {e}");
            // 失败返回原文，不阻塞界面
            Ok(text)
        }
    }
}

/// 翻译一段 HTML：标签原样保留，只翻标签之间的文本。
///
/// 按 `<...>` 切分，奇数位置是标签、偶数位置是文本。
/// 每个文本段单独翻（跳过纯空白和纯符号段）。
async fn translate_html(client: &reqwest::Client, html: &str) -> Result<String, String> {
    let mut out = String::with_capacity(html.len());
    let mut rest = html;

    while let Some(lt) = rest.find('<') {
        // 标签前的文本
        let text = &rest[..lt];
        if !text.trim().is_empty() {
            let (masked, terms) = protect_terms(text);
            match call_google(client, &masked).await {
                Ok(zh) => out.push_str(&restore_terms(&zh, &terms)),
                Err(_) => out.push_str(text), // 单段失败就保留原文
            }
        } else {
            out.push_str(text);
        }

        // 标签本身原样保留
        let Some(gt) = rest[lt..].find('>') else {
            out.push_str(&rest[lt..]);
            return Ok(out);
        };
        out.push_str(&rest[lt..lt + gt + 1]);
        rest = &rest[lt + gt + 1..];
    }
    out.push_str(rest);

    // 缓存整段结果，key 用原始 html
    if let Some(dir) = cache_dir() {
        let mut h = DefaultHasher::new();
        html.hash(&mut h);
        if std::fs::create_dir_all(&dir).is_ok() {
            let _ = std::fs::write(dir.join(format!("{:016x}.txt", h.finish())), &out);
        }
    }

    Ok(out)
}

/// 翻译时需要原样保留的术语。
///
/// 分两类：
///   1. Balatro 官方中文译名（Joker=小丑牌、Chips=筹码…）——翻成中文但要是对的
///   2. 不该翻的（框架名、mod 名、代码标识）——原样保留英文
const KEEP_EN: &[&str] = &[
    "Steamodded", "Talisman", "Lovely", "Balatro", "Thunderstore",
    "Brainstorm", "Immolate", "Maximus", "Pokermon", "Cryptid",
    "Malverk", "Showdown", "BMM", "API", "Lua", "DLL", "JSON",
    "Windows", "macOS", "Linux", "Proton", "Steam", "Steam Deck",
    "Flatpak", "AppImage", "GitHub", "Discord", "Nexus",
    // 文件扩展名（Google 会把 .zip 翻成「。拉链」）
    ".zip", ".rar", ".7z", ".tar", ".gz", ".exe", ".dll", ".lua",
    ".json", ".toml", ".md", ".txt", ".png", ".jpg", ".webp",
    ".sh", ".bat", ".ps1", ".appimage", ".flatpak", ".deb", ".rpm",
];

/// 这些词要翻，但必须用官方译名（占位后替换成正确中文）
const TERM_ZH: &[(&str, &str)] = &[
    ("Jokers", "小丑牌"),
    ("Joker", "小丑牌"),
    ("Tarots", "塔罗牌"),
    ("Tarot", "塔罗牌"),
    ("Blinds", "盲注"),
    ("Blind", "盲注"),
    ("Decks", "牌组"),
    ("Deck", "牌组"),
    ("Vouchers", "优惠券"),
    ("Voucher", "优惠券"),
    ("Enhancements", "增强牌"),
    ("Enhancement", "增强牌"),
    ("Seals", "蜡封"),
    ("Seal", "蜡封"),
    ("Editions", "版本"),
    ("Edition", "版本"),
    ("Chips", "筹码"),
    ("Mult", "倍率"),
    ("Ante", "底注"),
    ("Stake", "难度"),
    ("Consumables", "消耗牌"),
    ("Spectral", "幻灵牌"),
    ("Reroll", "重掷"),
];

/// 把术语换成占位符。返回 (替换后文本, 占位表)。
fn protect_terms(text: &str) -> (String, Vec<String>) {
    let mut out = text.to_string();
    let mut table: Vec<String> = Vec::new();

    // 先保护长的（Jokers 在 Joker 之前），否则 Joker 会先吃掉 Jokers 的前缀
    let mut all: Vec<(String, Option<String>)> = Vec::new();
    for t in KEEP_EN {
        all.push(((*t).to_string(), None));
    }
    for (en, zh) in TERM_ZH {
        all.push(((*en).to_string(), Some((*zh).to_string())));
    }
    all.sort_by(|a, b| b.0.len().cmp(&a.0.len()));

    for (term, zh) in all {
        let mut result = String::new();
        let mut rest = out.as_str();
        while let Some(pos) = find_word(rest, &term) {
            result.push_str(&rest[..pos]);
            // 记录原始词形 + 目标中文（None 表示原样保留英文）
            table.push(match &zh {
                Some(z) => format!("{z}"),
                None => term.clone(),
            });
            result.push_str(&format!("\u{27e6}{}\u{27e7}", table.len() - 1));
            rest = &rest[pos + term.len()..];
        }
        result.push_str(rest);
        out = result;
    }

    (out, table)
}

/// 在 text 里找 term，要求两侧不是字母数字（避免 Steam 匹配到 Steamodded 内部）。
///
/// 对以标点开头的词（`.zip`）放宽规则：只要求左侧不是字母数字，
/// 因为扩展名后面常直接跟空格或标点。
fn find_word(text: &str, term: &str) -> Option<usize> {
    let lower_text = text.to_lowercase();
    let lower_term = term.to_lowercase();
    let starts_with_punct = term
        .chars()
        .next()
        .map(|c| !c.is_alphanumeric())
        .unwrap_or(false);

    let mut start = 0;
    while let Some(rel) = lower_text[start..].find(&lower_term) {
        let pos = start + rel;
        let end = pos + term.len();
        let before_ok = pos == 0
            || !text[..pos]
                .chars()
                .last()
                .map(|c| c.is_alphanumeric())
                .unwrap_or(false);
        // 以标点开头的词（.zip）不检查右侧，避免 `.zip` 后面跟 `。` 时匹配失败
        let after_ok = starts_with_punct
            || end >= text.len()
            || !text[end..]
                .chars()
                .next()
                .map(|c| c.is_alphanumeric())
                .unwrap_or(false);
        if before_ok && after_ok {
            return Some(pos);
        }
        start = pos + 1;
    }
    None
}

/// 占位符换回。中文占位直接替换，英文占位原样保留。
fn restore_terms(text: &str, table: &[String]) -> String {
    let mut out = text.to_string();
    for (i, val) in table.iter().enumerate() {
        // Google 偶尔会在占位符里加空格，宽松匹配
        for pat in [
            format!("\u{27e6}{i}\u{27e7}"),
            format!("\u{27e6} {i} \u{27e7}"),
            format!("\u{27e6}{i} \u{27e7}"),
        ] {
            out = out.replace(&pat, val);
        }
    }
    post_fix(&out)
}

/// 译后修正：Google 在技术语境下常译错的词。
///
/// 这些问题靠术语表挡不住——比如 Manager 在普通句子里确实该译「经理」，
/// 只有在 mod 管理器语境下才是「管理器」。所以放在译后统一纠正。
fn post_fix(text: &str) -> String {
    const FIXES: &[(&str, &str)] = &[
        ("经理错误", "管理器错误"),
        ("模组经理", "模组管理器"),
        ("mod 经理", "mod 管理器"),
        ("经理器", "管理器"),
        ("小丑们", "小丑牌"),
        ("小丑牌们", "小丑牌"),
        ("鬼牌", "小丑牌"),
        ("百叶窗", "盲注"),
        ("甲板", "牌组"),
        ("芯片", "筹码"),
        ("乘法器", "倍率"),
        ("赌注", "底注"),
        ("凭证", "优惠券"),
        ("蒸汽熏制", "Steamodded"),
        ("头脑风暴", "Brainstorm"),
        ("巴拉特罗", "Balatro"),
        ("。拉链", ".zip"),
        ("。压缩", ".zip"),
        ("拉链文件", "zip 文件"),
        ("机器人", "bot"),
        ("分叉", "fork"),
        ("叉子", "fork"),
    ];
    let mut out = text.to_string();
    for (wrong, right) in FIXES {
        out = out.replace(wrong, right);
    }
    out
}

/// 从 Thunderstore 详情页取完整 README（HTML）。
///
/// Thunderstore 的 API `description` 字段只有一行摘要，
/// 完整 README 由前端通过 React Router 的 `.data` 端点加载：
///
///     https://thunderstore.io/c/balatro/p/{owner}/{name}/.data
///
/// 返回的是一个扁平 JSON 数组（RSC 风格），里面有一项
/// `"readme" -> {"html": "<h1>...</h1>..."}`。
/// 这个端点只有 6~10KB，比下载整个包（可能 2.5MB）快几十倍。
///
/// 结果按 URL 缓存，同一个 mod 只请求一次。
#[tauri::command]
pub async fn fetch_package_readme(package_url: String) -> Result<String, String> {
    let url = package_url.trim().trim_end_matches('/');
    if url.is_empty() {
        return Err("empty package_url".to_string());
    }

    // 缓存
    let Some(dir) = cache_dir() else {
        return Err("no cache dir".to_string());
    };
    let mut h = DefaultHasher::new();
    url.hash(&mut h);
    let cache_file = dir.join(format!("readme-{:016x}.html", h.finish()));
    if let Ok(s) = std::fs::read_to_string(&cache_file) {
        if !s.trim().is_empty() {
            return Ok(s);
        }
    }

    let client = reqwest::Client::builder()
        .build()
        .map_err(|e| e.to_string())?;

    let data_url = format!("{url}.data");
    let resp = client
        .get(&data_url)
        .header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64)")
        .timeout(Duration::from_secs(15))
        .send()
        .await
        .map_err(|e| format!("request failed: {e}"))?;

    if !resp.status().is_success() {
        return Err(format!("status {}", resp.status()));
    }

    let body: serde_json::Value = resp
        .json()
        .await
        .map_err(|e| format!("json failed: {e}"))?;

    let html = find_readme_html(&body).ok_or_else(|| "no readme in response".to_string())?;

    if html.trim().is_empty() {
        return Err("readme is empty".to_string());
    }

    if std::fs::create_dir_all(&dir).is_ok() {
        let _ = std::fs::write(&cache_file, &html);
    }

    Ok(html)
}

/// 在扁平化的 RSC 数组里找 readme 的 html。
///
/// 结构形如：
///     [..., "data", {"_11":12}, "readme", {"_13":14,...}, "html", "<h1>...</h1>", ...]
/// 也就是 `"readme"` 之后某处会出现 `"html"` 键和它的值。
fn find_readme_html(v: &serde_json::Value) -> Option<String> {
    let arr = v.as_array()?;

    // 找 "readme" 标记的位置
    let mut start = None;
    for (i, item) in arr.iter().enumerate() {
        if item.as_str() == Some("readme") {
            start = Some(i);
            break;
        }
    }
    let start = start?;

    // 从 readme 之后找 "html" 键，取它后面那个字符串值
    let mut i = start;
    while i + 1 < arr.len() {
        if arr[i].as_str() == Some("html") {
            if let Some(s) = arr[i + 1].as_str() {
                // 排除空值和明显不是 README 的短串
                if s.len() > 20 && s.contains('<') {
                    return Some(s.to_string());
                }
            }
        }
        i += 1;
    }
    None
}
