use std::cmp::Ordering;
use std::path::PathBuf;

use crate::assets::{ensure_assets_dirs_async, ensure_details_cache_dir_async, safe_slug};
use crate::bmi::{self, BmiClient, SortMode, SyncCache};
use crate::lfs::{LfsError, resolve_lfs_pointer_bytes};
use crate::models::{ModDownloads, ModMeta};
use bmm_lib::errors::AppError;
use serde::{Deserialize, Serialize};

const BMI_CACHE_FILE: &str = "bmi_mods_cache";
const THUMB_CACHE_TTL_SECS: u64 = 60 * 60 * 24 * 7;
const MOD_DETAILS_CACHE_TTL_SECS: u64 = 60 * 60 * 48; // 48 hours

/// Unified mod details response - fetches all needed data in one API call
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ModDetails {
    pub description: String,
    pub requires_steamodded: bool,
    pub requires_talisman: bool,
    pub repo_url: Option<String>,
    #[serde(default)]
    pub cached_at_unix: u64,
}

/// Get all mod details in a single API call (description, requirements, repo URL)
/// This replaces 3 separate `fetch_mod` calls with 1.
/// Results are cached to disk to avoid repeated network requests.
/// Cache expires after 48 hours to pick up description updates.
#[tauri::command]
pub async fn get_mod_details(title: String, _dir_name: String) -> Result<ModDetails, String> {
    let details_dir = ensure_details_cache_dir_async().await?;
    let slug = safe_slug(&title);
    let cache_path = details_dir.join(format!("{slug}.json"));

    // Check for cached mod details first
    if let Ok(cached_json) = tokio::fs::read_to_string(&cache_path).await
        && let Ok(cached) = serde_json::from_str::<ModDetails>(&cached_json)
        // Validate cached data has meaningful content and is not expired
        && !cached.description.trim().is_empty()
        && is_meaningful_description(&cached.description, &title)
        && is_cache_fresh(cached.cached_at_unix, MOD_DETAILS_CACHE_TTL_SECS)
    {
        log::debug!("Mod details cache hit: title='{}'", title);
        return Ok(cached);
    }

    // 缓存未命中：不再请求 BMI（服务已停服，每次都要等 4 次重试超时，
    // 打开一个 mod 就卡几秒还刷一屏 DEBUG 日志）。
    // 详情改由前端从 Thunderstore 的 .data 端点直接取 README，
    // 这里只返回空壳，让前端走自己的路径。
    log::debug!("Mod details: local-only mode, skipping BMI for '{}'", title);
    let mod_details = ModDetails {
        description: String::new(),
        requires_steamodded: false,
        requires_talisman: false,
        repo_url: None,
        cached_at_unix: 0,
    };

    Ok(mod_details)
}

#[tauri::command]
pub async fn list_repo_mods() -> Result<Vec<String>, String> {
    let items = fetch_repo_mods(None).await?;
    let mut out: Vec<String> = items.into_iter().map(|item| item.dir_name).collect();
    out.sort();
    Ok(out)
}

#[tauri::command]
pub async fn get_repo_file(path: &str) -> Result<String, String> {
    // BMI 服务已停服，这里不再请求网络。
    // 详情内容改由前端的 fetch_package_readme（Thunderstore .data 端点）提供。
    let _ = path;
    Err("BMI repo file unavailable (local-only build)".to_string())
}

#[allow(non_snake_case)]
#[tauri::command]
pub async fn get_repo_thumbnail_url(dirName: String) -> Result<Option<String>, String> {
    // BMI 服务已停服。缩略图改用 Thunderstore 的 icon（catalog 里 image_url 已经带了），
    // 不再走 BMI 的 thumbnails 端点。
    let _ = dirName;
    Ok(None)
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ArchiveModItem {
    pub dir_name: String,
    pub meta: ModMeta,
    pub description: String,
    pub image_url: String,
    #[serde(default)]
    pub has_thumbnail: bool,
    /// 中文标题（机翻）。仅用于界面展示。
    ///
    /// `dir_name` 和 `meta.title` 同时是安装状态、启用状态、文件夹名推导的键，
    /// 不能翻译；译文单独放这里，前端渲染时优先用它。
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub display_name: Option<String>,
}

/// 本地 catalog.json 的位置。
///
/// 上游用 BMI HTTP 服务拉目录，但那个服务已随项目归档停服。
/// 这里改为读随包分发的 catalog.json（由 awesome-balatro 解析生成）。
///
/// 查找顺序：
///   1. 环境变量 BMM_CATALOG_PATH（调试用）
///   2. 可执行文件同目录的 catalog.json
///   3. 可执行文件同目录的 resources/catalog.json（Tauri bundle 布局）
fn local_catalog_path() -> Option<PathBuf> {
    if let Ok(p) = std::env::var("BMM_CATALOG_PATH") {
        let path = PathBuf::from(p);
        if path.is_file() {
            return Some(path);
        }
    }

    let exe = std::env::current_exe().ok()?;
    let dir = exe.parent()?;
    for candidate in [
        dir.join("catalog.json"),
        dir.join("resources").join("catalog.json"),
    ] {
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

#[derive(Deserialize)]
struct LocalCatalog {
    #[serde(default)]
    items: Vec<ArchiveModItem>,
}

/// 读本地 catalog.json。失败返回 None。
async fn load_local_catalog() -> Option<Vec<ArchiveModItem>> {
    let path = local_catalog_path()?;
    let data = tokio::fs::read_to_string(&path).await.ok()?;
    let catalog: LocalCatalog = serde_json::from_str(&data).ok()?;
    if catalog.items.is_empty() {
        return None;
    }
    log::info!(
        "Loaded local catalog: {} mods from {}",
        catalog.items.len(),
        path.display()
    );
    Some(catalog.items)
}

// Fetch mod metadata and descriptions.
//
// 数据源优先级：
//   1. 本地 catalog.json（awesome-balatro 解析产物，中文描述）
//   2. BMI HTTP 服务（上游原逻辑，已停服，仅作兜底）
//
// 本地 mod 由 get_detected_local_mods / get_installed_mods_from_db 扫描 Mods 目录得到。
#[tauri::command]
pub async fn fetch_repo_mods(sort: Option<String>) -> Result<Vec<ArchiveModItem>, String> {
    let sort_mode = SortMode::from_optional(sort.clone());

    if let Some(mut items) = load_local_catalog().await {
        sort_archive_items(&mut items, sort_mode);
        return Ok(items);
    }

    log::warn!("No local catalog.json found, falling back to BMI (likely offline)");
    let client = BmiClient::new()?;
    client.check_health().await.map_err(|e| {
        let msg = format!("BMI health check failed: {e}");
        log::warn!("{msg}");
        msg
    })?;
    let (cache_dir, cache_file) = bmi_cache_paths(sort.as_deref())?;
    let cache = load_bmi_cache(&cache_file).await;

    let (mut items, mut latest_updated) = if let Some(existing) = cache.as_ref() {
        (existing.items.clone(), existing.last_updated_at.clone())
    } else {
        (Vec::new(), None)
    };
    if items.iter().any(|item| {
        if !item.has_thumbnail {
            return false;
        }
        let url = item.image_url.trim();
        url.is_empty() || !(url.starts_with("http://") || url.starts_with("https://"))
    }) {
        items.clear();
        latest_updated = None;
    }
    if items.iter().any(|item| item.meta.downloads.is_none()) {
        items.clear();
        latest_updated = None;
    }

    let force_full_refresh = matches!(sort_mode, SortMode::DownloadsAsc | SortMode::DownloadsDesc);
    if force_full_refresh || items.is_empty() || latest_updated.is_none() {
        let (fresh, updated_at) = client.fetch_all_mods(sort_mode).await.map_err(|e| {
            let msg = format!("BMI fetch_all_mods failed: {e}");
            log::warn!("{msg}");
            msg
        })?;
        items = fresh;
        latest_updated = updated_at;
    } else if let Some(since) = latest_updated.clone() {
        let (changed, updated_at) =
            client
                .fetch_changed_mods(&since, sort_mode)
                .await
                .map_err(|e| {
                    let msg = format!("BMI fetch_changed_mods failed: {e}");
                    log::warn!("{msg}");
                    msg
                })?;
        if !changed.is_empty() {
            items = bmi::apply_changed(&items, changed, &client)?;
        }
        latest_updated = bmi::pick_latest_updated(latest_updated, updated_at);
    }
    if !matches!(sort_mode, SortMode::DownloadsAsc | SortMode::DownloadsDesc) {
        let _ = client.refresh_downloads(&mut items, sort_mode).await;
        sort_archive_items(&mut items, sort_mode);
    }

    // Persist cache for future incremental sync
    let cache_state = SyncCache {
        last_updated_at: latest_updated,
        items: items.clone(),
    };
    let _ = tokio::fs::create_dir_all(&cache_dir).await;
    if let Ok(json) = serde_json::to_string_pretty(&cache_state) {
        let _ = tokio::fs::write(&cache_file, json).await;
    }

    Ok(items)
}
#[tauri::command]
pub async fn fetch_repo_downloads(
    sort: Option<String>,
) -> Result<std::collections::HashMap<String, ModDownloads>, String> {
    // 目录功能已停用（见 fetch_repo_mods），不再请求网络
    let _ = sort;
    Ok(std::collections::HashMap::new())
}

fn bmi_cache_paths(sort: Option<&str>) -> Result<(PathBuf, PathBuf), String> {
    let config_dir = dirs::config_dir()
        .ok_or_else(|| AppError::DirNotFound(PathBuf::from("config directory")).to_string())?;
    let cache_dir = config_dir.join("Balatro").join("mod_index_cache");
    let suffix = sort
        .unwrap_or("default")
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c } else { '_' })
        .collect::<String>();
    let cache_file = cache_dir.join(format!("{BMI_CACHE_FILE}_{suffix}.json"));
    Ok((cache_dir, cache_file))
}

async fn load_bmi_cache(cache_file: &PathBuf) -> Option<SyncCache> {
    tokio::fs::read_to_string(cache_file)
        .await
        .ok()
        .and_then(|s| serde_json::from_str::<SyncCache>(&s).ok())
}

fn sort_archive_items(items: &mut [ArchiveModItem], sort_mode: SortMode) {
    match sort_mode {
        SortMode::NameAsc => items.sort_by(|a, b| {
            let a_key = a.meta.title.to_lowercase();
            let b_key = b.meta.title.to_lowercase();
            match a_key.cmp(&b_key) {
                Ordering::Equal => a.dir_name.cmp(&b.dir_name),
                other => other,
            }
        }),
        SortMode::NameDesc => items.sort_by(|a, b| {
            let a_key = a.meta.title.to_lowercase();
            let b_key = b.meta.title.to_lowercase();
            match b_key.cmp(&a_key) {
                Ordering::Equal => a.dir_name.cmp(&b.dir_name),
                other => other,
            }
        }),
        SortMode::UpdatedAsc => {
            items.sort_by(|a, b| match a.meta.last_updated.cmp(&b.meta.last_updated) {
                Ordering::Equal => a.dir_name.cmp(&b.dir_name),
                other => other,
            })
        }
        SortMode::UpdatedDesc => {
            items.sort_by(|a, b| match b.meta.last_updated.cmp(&a.meta.last_updated) {
                Ordering::Equal => a.dir_name.cmp(&b.dir_name),
                other => other,
            })
        }
        SortMode::DownloadsAsc | SortMode::DownloadsDesc => {}
    }
}

async fn is_thumb_fresh_async(path: &std::path::Path) -> bool {
    let modified = match tokio::fs::metadata(path).await.and_then(|m| m.modified()) {
        Ok(ts) => ts,
        Err(_) => return false,
    };
    let age = match std::time::SystemTime::now().duration_since(modified) {
        Ok(d) => d,
        Err(_) => return false,
    };
    age.as_secs() < THUMB_CACHE_TTL_SECS
}

#[tauri::command]
pub async fn get_cached_thumbnail_by_title(title: String) -> Result<Option<String>, String> {
    let (thumbs_dir, _) = ensure_assets_dirs_async().await?;
    let slug = safe_slug(&title);
    let path = thumbs_dir.join(format!("{slug}.jpg"));
    if tokio::fs::metadata(&path).await.is_err() {
        return Ok(None);
    }
    if !is_thumb_fresh_async(&path).await {
        let _ = tokio::fs::remove_file(&path).await;
        return Ok(None);
    }
    Ok(Some(
        path.to_str()
            .ok_or_else(|| format!("Failed to convert thumbnail path: {}", path.display()))?
            .to_string(),
    ))
}

/// Return a map of title -> cached thumbnail path for the given titles (if present).
#[tauri::command]
pub async fn get_cached_thumbnails_map(
    titles: Vec<String>,
) -> Result<std::collections::HashMap<String, String>, String> {
    let (thumbs_dir, _) = ensure_assets_dirs_async().await?;
    let mut out = std::collections::HashMap::new();
    for title in titles {
        let slug = safe_slug(&title);
        let path = thumbs_dir.join(format!("{slug}.jpg"));
        let exists = tokio::fs::metadata(&path).await.is_ok();
        if exists && is_thumb_fresh_async(&path).await {
            if let Some(s) = path.to_str() {
                out.insert(title, s.to_string());
            }
        } else if exists {
            let _ = tokio::fs::remove_file(&path).await;
        }
    }
    Ok(out)
}

#[tauri::command]
pub async fn cache_thumbnail_from_url(
    title: String,
    url: String,
    state: tauri::State<'_, crate::state::AppState>,
) -> Result<bool, String> {
    // If present, no-op quickly
    let (thumbs_dir, _) = ensure_assets_dirs_async().await?;
    let slug = safe_slug(&title);
    let path = thumbs_dir.join(format!("{slug}.jpg"));
    if tokio::fs::metadata(&path).await.is_ok() {
        if is_thumb_fresh_async(&path).await {
            return Ok(false);
        }
        let _ = tokio::fs::remove_file(&path).await;
    }

    // Enqueue background fetch with 429-aware backoff; return immediately
    log::info!("Thumbnail enqueue: title='{}' url='{}'", title, url);
    state.thumbs.enqueue(title, url);
    Ok(false)
}

#[tauri::command]
pub async fn get_cached_installed_thumbnail(
    title: String,
    dir_name: String,
    state: tauri::State<'_, crate::state::AppState>,
) -> Result<Option<String>, String> {
    let installed = {
        let db = state.db.lock().unwrap_or_else(|e| e.into_inner());
        db.get_installed_mods()
            .map_err(|e| e.to_string())?
            .into_iter()
            .any(|m| m.name.eq_ignore_ascii_case(&title))
    };
    if !installed {
        return Ok(None);
    }

    let (thumbs_dir, _) = ensure_assets_dirs_async().await?;
    let slug = safe_slug(&title);
    let path = thumbs_dir.join(format!("{slug}.jpg"));
    if tokio::fs::metadata(&path).await.is_ok() {
        if !is_thumb_fresh_async(&path).await {
            let _ = tokio::fs::remove_file(&path).await;
        } else {
            return Ok(Some(
                path.to_str()
                    .ok_or_else(|| "Failed to convert thumbnail path".to_string())?
                    .to_string(),
            ));
        }
    }

    // 未缓存：不再从 BMI 下载缩略图（服务已停服）。
    // Thunderstore 的 icon 由 catalog 的 image_url 直接给出，前端走那条路。
    let _ = (&title, &dir_name, &state);
    Ok(None)
}

#[tauri::command]
pub async fn get_description_cached_or_remote(
    title: String,
    dir_name: String,
    _state: tauri::State<'_, crate::state::AppState>,
) -> Result<String, String> {
    let (_, descs_dir) = ensure_assets_dirs_async().await?;
    let slug = safe_slug(&title);
    let path = descs_dir.join(format!("{slug}.md"));

    // Always prefer cached copy if present
    if tokio::fs::metadata(&path).await.is_ok() {
        let cached = tokio::fs::read_to_string(&path).await.map_err(|e| {
            AppError::FileRead {
                path: path.clone(),
                source: e.to_string(),
            }
            .to_string()
        })?;
        if !cached.trim().is_empty() && is_meaningful_description(&cached, &title) {
            return Ok(cached);
        }
    }

    // 缓存未命中：不再请求 BMI（已停服）。
    // 完整简介由前端的 fetch_package_readme 从 Thunderstore .data 端点取。
    let _ = dir_name;
    Ok(String::new())
}

/// Pick the best description from available sources.
/// Prefers the longer/more complete version to avoid truncated summaries.
fn pick_best_description(
    html: Option<&str>,
    markdown: Option<&str>,
    summary: Option<&str>,
) -> String {
    let html_text = html.filter(|s| !s.trim().is_empty());
    let md_text = markdown.filter(|s| !s.trim().is_empty());
    let summary_text = summary.filter(|s| !s.trim().is_empty());

    // Compare normalized lengths to pick the most complete version
    let html_len = html_text.map(|s| normalize_plaintext(s).len()).unwrap_or(0);
    let md_len = md_text.map(|s| normalize_plaintext(s).len()).unwrap_or(0);

    // Prefer markdown if it's significantly longer (more than 50% longer),
    // as HTML might be a truncated summary while markdown has full content
    if md_len > html_len + html_len / 2 {
        return md_text.unwrap().to_string();
    }

    // Otherwise prefer HTML if available (it's pre-rendered)
    if let Some(html) = html_text {
        return html.to_string();
    }

    // Fall back to markdown
    if let Some(md) = md_text {
        return md.to_string();
    }

    // Last resort: summary
    summary_text.unwrap_or("").to_string()
}

fn is_meaningful_description(text: &str, title: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() {
        return false;
    }
    let normalized_text = normalize_plaintext(trimmed);
    if normalized_text.is_empty() {
        return false;
    }
    if normalized_text.len() < 24 {
        return false;
    }
    let normalized_title = normalize_plaintext(title);
    normalized_text != normalized_title
}

fn is_cache_fresh(cached_at_unix: u64, ttl_secs: u64) -> bool {
    if cached_at_unix == 0 {
        return false;
    }
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0);
    now.saturating_sub(cached_at_unix) < ttl_secs
}

fn normalize_plaintext(text: &str) -> String {
    let cleaned = strip_markdown_images_and_links(text);
    let mut out = String::with_capacity(cleaned.len());
    let mut in_tag = false;
    for ch in cleaned.chars() {
        match ch {
            '<' => in_tag = true,
            '>' => in_tag = false,
            _ if in_tag => continue,
            _ => out.push(ch),
        }
    }
    out.to_lowercase()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn strip_markdown_images_and_links(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut chars = text.chars().peekable();
    while let Some(ch) = chars.next() {
        if ch == '!' && chars.peek() == Some(&'[') {
            chars.next();
            let mut alt = String::new();
            let mut found_bracket = false;
            for c in chars.by_ref() {
                if c == ']' {
                    found_bracket = true;
                    break;
                }
                alt.push(c);
            }
            if found_bracket && chars.peek() == Some(&'(') {
                chars.next();
                let mut found_paren = false;
                for c in chars.by_ref() {
                    if c == ')' {
                        found_paren = true;
                        break;
                    }
                }
                if found_paren {
                    continue;
                }
            }
            out.push('!');
            out.push('[');
            out.push_str(&alt);
            if found_bracket {
                out.push(']');
            }
            continue;
        }
        if ch == '[' {
            let mut label = String::new();
            let mut found_bracket = false;
            for c in chars.by_ref() {
                if c == ']' {
                    found_bracket = true;
                    break;
                }
                label.push(c);
            }
            if found_bracket && chars.peek() == Some(&'(') {
                chars.next();
                let mut found_paren = false;
                for c in chars.by_ref() {
                    if c == ')' {
                        found_paren = true;
                        break;
                    }
                }
                if found_paren {
                    out.push_str(&label);
                    continue;
                }
            }
            out.push('[');
            out.push_str(&label);
            if found_bracket {
                out.push(']');
            }
            continue;
        }
        out.push(ch);
    }
    out
}

#[tauri::command]
pub async fn get_mod_requirements(dir_name: String) -> Result<(bool, bool), String> {
    // BMI 已停服；依赖信息已由 catalog 的 meta 字段提供
    let _ = dir_name;
    Ok((false, false))
}

#[tauri::command]
pub async fn get_mod_repo_url(dir_name: String) -> Result<Option<String>, String> {
    // BMI 已停服；repo URL 已由 catalog 的 meta.repo 提供（Thunderstore 页面地址）
    let _ = dir_name;
    Ok(None)
}

#[tauri::command]
pub async fn get_cached_description_by_title(title: String) -> Result<Option<String>, String> {
    let (_, descs_dir) = ensure_assets_dirs_async().await?;
    let slug = safe_slug(&title);
    let path = descs_dir.join(format!("{slug}.md"));
    if tokio::fs::metadata(&path).await.is_err() {
        return Ok(None);
    }
    let text = tokio::fs::read_to_string(&path).await.map_err(|e| {
        AppError::FileRead {
            path: path.clone(),
            source: e.to_string(),
        }
        .to_string()
    })?;
    Ok(Some(text))
}

// ============ Batch Thumbnails (Raw URLs) ============

#[derive(Debug, Clone, Deserialize)]
pub struct ModThumbInput {
    pub title: String,
    pub dir_name: String,
}

#[tauri::command]
pub async fn batch_fetch_thumbnails_repo(inputs: Vec<ModThumbInput>) -> Result<u32, String> {
    use futures::{StreamExt, stream};

    // Ensure output directory exists early
    let (thumbs_dir, _) = ensure_assets_dirs_async().await?;

    // Filter out inputs already cached (async check)
    let mut pending: Vec<ModThumbInput> = Vec::new();
    for m in inputs {
        let slug = safe_slug(&m.title);
        let path = thumbs_dir.join(format!("{slug}.jpg"));
        if tokio::fs::metadata(&path).await.is_err() {
            pending.push(m);
        }
    }
    if pending.is_empty() {
        return Ok(0);
    }

    // 不再从 BMI 批量下载缩略图（服务已停服）。
    // Thunderstore 的 icon 由 catalog 的 image_url 直接给出，前端自己加载。
    let _ = (&thumbs_dir, &pending);
    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    // ==================== strip_markdown_images_and_links tests ====================

    #[test]
    fn test_strip_markdown_image_basic() {
        let input = "Hello ![alt text](http://example.com/image.png) world";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, "Hello  world");
    }

    #[test]
    fn test_strip_markdown_image_multiple() {
        let input = "![img1](url1) text ![img2](url2)";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, " text ");
    }

    #[test]
    fn test_strip_markdown_link_basic() {
        let input = "Check out [this link](http://example.com) now";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, "Check out this link now");
    }

    #[test]
    fn test_strip_markdown_link_preserves_label() {
        let input = "[Click Here](http://example.com)";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, "Click Here");
    }

    #[test]
    fn test_strip_markdown_mixed() {
        let input = "![logo](logo.png) Visit [our site](http://example.com) for more";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, " Visit our site for more");
    }

    #[test]
    fn test_strip_markdown_nested_brackets() {
        let input = "Text [label with [nested] brackets](url) more";
        let result = strip_markdown_images_and_links(input);
        // The parser stops at first ], so "label with [nested" becomes the label
        assert!(result.contains("label with [nested"));
    }

    #[test]
    fn test_strip_markdown_incomplete_image() {
        let input = "![alt text without closing paren";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, "![alt text without closing paren");
    }

    #[test]
    fn test_strip_markdown_incomplete_link() {
        let input = "[link text] no url";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, "[link text] no url");
    }

    #[test]
    fn test_strip_markdown_empty_input() {
        let result = strip_markdown_images_and_links("");
        assert_eq!(result, "");
    }

    #[test]
    fn test_strip_markdown_no_markdown() {
        let input = "Plain text without any markdown";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, input);
    }

    #[test]
    fn test_strip_markdown_only_exclamation() {
        let input = "Hello! World";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, "Hello! World");
    }

    #[test]
    fn test_strip_markdown_only_brackets() {
        let input = "Array[0] = value";
        let result = strip_markdown_images_and_links(input);
        assert_eq!(result, "Array[0] = value");
    }

    // ==================== normalize_plaintext tests ====================

    #[test]
    fn test_normalize_plaintext_basic() {
        let result = normalize_plaintext("Hello World");
        assert_eq!(result, "hello world");
    }

    #[test]
    fn test_normalize_plaintext_strips_html() {
        let result = normalize_plaintext("<p>Hello</p> <b>World</b>");
        assert_eq!(result, "hello world");
    }

    #[test]
    fn test_normalize_plaintext_strips_markdown_links() {
        let result = normalize_plaintext("Check [this](http://url) out");
        assert_eq!(result, "check this out");
    }

    #[test]
    fn test_normalize_plaintext_strips_markdown_images() {
        let result = normalize_plaintext("Image: ![alt](url) here");
        assert_eq!(result, "image: here");
    }

    #[test]
    fn test_normalize_plaintext_normalizes_whitespace() {
        let result = normalize_plaintext("  Multiple   spaces   here  ");
        assert_eq!(result, "multiple spaces here");
    }

    #[test]
    fn test_normalize_plaintext_lowercase() {
        let result = normalize_plaintext("UPPERCASE TEXT");
        assert_eq!(result, "uppercase text");
    }

    #[test]
    fn test_normalize_plaintext_mixed_case() {
        let result = normalize_plaintext("MiXeD CaSe TeXt");
        assert_eq!(result, "mixed case text");
    }

    #[test]
    fn test_normalize_plaintext_empty() {
        let result = normalize_plaintext("");
        assert_eq!(result, "");
    }

    #[test]
    fn test_normalize_plaintext_only_whitespace() {
        let result = normalize_plaintext("   \t\n  ");
        assert_eq!(result, "");
    }

    #[test]
    fn test_normalize_plaintext_complex_html() {
        let result = normalize_plaintext("<div class=\"foo\">Content <span>here</span></div>");
        assert_eq!(result, "content here");
    }

    #[test]
    fn test_normalize_plaintext_unclosed_tag() {
        let result = normalize_plaintext("Before <unclosed After");
        // Everything after '<' until '>' is stripped, but no '>' means rest is stripped
        assert_eq!(result, "before");
    }

    #[test]
    fn test_normalize_plaintext_nested_tags() {
        let result = normalize_plaintext("<outer><inner>text</inner></outer>");
        assert_eq!(result, "text");
    }

    // ==================== is_meaningful_description tests ====================

    #[test]
    fn test_meaningful_description_empty() {
        assert!(!is_meaningful_description("", "Test Mod"));
    }

    #[test]
    fn test_meaningful_description_whitespace_only() {
        assert!(!is_meaningful_description("   \n\t  ", "Test Mod"));
    }

    #[test]
    fn test_meaningful_description_too_short() {
        assert!(!is_meaningful_description("Short", "Test Mod"));
        assert!(!is_meaningful_description("A bit longer text", "Mod")); // < 24 chars normalized
    }

    #[test]
    fn test_meaningful_description_same_as_title() {
        assert!(!is_meaningful_description("Test Mod", "Test Mod"));
        assert!(!is_meaningful_description("TEST MOD", "test mod")); // case insensitive
    }

    #[test]
    fn test_meaningful_description_valid() {
        let desc = "This is a comprehensive description of the mod that explains what it does";
        assert!(is_meaningful_description(desc, "Cool Mod"));
    }

    #[test]
    fn test_meaningful_description_with_markdown() {
        let desc = "A [link](url) and ![image](url) with enough text to be meaningful description";
        assert!(is_meaningful_description(desc, "My Mod"));
    }

    #[test]
    fn test_meaningful_description_only_images() {
        // If description is only images, normalized text becomes empty
        assert!(!is_meaningful_description(
            "![img](url)![img2](url2)",
            "Mod"
        ));
    }

    #[test]
    fn test_meaningful_description_html_only() {
        assert!(!is_meaningful_description("<div></div><p></p>", "Mod"));
    }

    #[test]
    fn test_meaningful_description_title_in_description() {
        // Description that contains title but has more content
        let desc = "Cool Mod - This mod adds amazing features and functionality to the game";
        assert!(is_meaningful_description(desc, "Cool Mod"));
    }

    #[test]
    fn test_meaningful_description_exactly_24_chars() {
        // Exactly 24 characters normalized should pass length check
        let desc = "abcdefghijklmnopqrstuvwx"; // 24 chars
        assert!(is_meaningful_description(desc, "Other"));
    }

    #[test]
    fn test_meaningful_description_23_chars() {
        // 23 characters should fail
        let desc = "abcdefghijklmnopqrstuvw"; // 23 chars
        assert!(!is_meaningful_description(desc, "Other"));
    }

    // ==================== bmi_cache_paths tests ====================

    #[test]
    fn test_bmi_cache_paths_default() {
        let result = bmi_cache_paths(None);
        assert!(result.is_ok());
        let (cache_dir, cache_file) = result.unwrap();
        assert!(cache_dir.to_string_lossy().contains("mod_index_cache"));
        assert!(
            cache_file
                .to_string_lossy()
                .contains("bmi_mods_cache_default.json")
        );
    }

    #[test]
    fn test_bmi_cache_paths_with_sort() {
        let result = bmi_cache_paths(Some("name_asc"));
        assert!(result.is_ok());
        let (_, cache_file) = result.unwrap();
        assert!(
            cache_file
                .to_string_lossy()
                .contains("bmi_mods_cache_name_asc.json")
        );
    }

    #[test]
    fn test_bmi_cache_paths_sanitizes_special_chars() {
        let result = bmi_cache_paths(Some("name/desc:test"));
        assert!(result.is_ok());
        let (_, cache_file) = result.unwrap();
        // Special chars should be replaced with underscores in the filename
        let filename = cache_file.file_name().unwrap().to_string_lossy();
        assert!(filename.contains("name_desc_test"));
        assert!(!filename.contains(":"));
    }

    #[test]
    fn test_bmi_cache_paths_empty_sort() {
        let result = bmi_cache_paths(Some(""));
        assert!(result.is_ok());
        let (_, cache_file) = result.unwrap();
        // Empty string results in empty suffix
        assert!(
            cache_file
                .to_string_lossy()
                .contains("bmi_mods_cache_.json")
        );
    }

    // ==================== sort_archive_items tests ====================

    fn make_test_item(title: &str, dir_name: &str, last_updated: u64) -> ArchiveModItem {
        ArchiveModItem {
            dir_name: dir_name.to_string(),
            meta: ModMeta {
                title: title.to_string(),
                author: String::new(),
                repo: String::new(),
                version: String::new(),
                last_updated,
                categories: vec![],
                requires_steamodded: false,
                requires_talisman: false,
                downloads: None,
                download_url: None,
                folder_name: String::new(),
                automatic_version_check: false,
            },
            description: String::new(),
            image_url: String::new(),
            has_thumbnail: false,
        }
    }

    #[test]
    fn test_sort_archive_items_name_asc() {
        let mut items = vec![
            make_test_item("Zebra Mod", "zebra", 1000),
            make_test_item("Apple Mod", "apple", 1000),
            make_test_item("Mango Mod", "mango", 1000),
        ];

        sort_archive_items(&mut items, SortMode::NameAsc);

        assert_eq!(items[0].meta.title, "Apple Mod");
        assert_eq!(items[1].meta.title, "Mango Mod");
        assert_eq!(items[2].meta.title, "Zebra Mod");
    }

    #[test]
    fn test_sort_archive_items_name_desc() {
        let mut items = vec![
            make_test_item("Apple Mod", "apple", 1000),
            make_test_item("Zebra Mod", "zebra", 1000),
            make_test_item("Mango Mod", "mango", 1000),
        ];

        sort_archive_items(&mut items, SortMode::NameDesc);

        assert_eq!(items[0].meta.title, "Zebra Mod");
        assert_eq!(items[1].meta.title, "Mango Mod");
        assert_eq!(items[2].meta.title, "Apple Mod");
    }

    #[test]
    fn test_sort_archive_items_name_case_insensitive() {
        let mut items = vec![
            make_test_item("ZEBRA", "z", 1000),
            make_test_item("apple", "a", 1000),
            make_test_item("Mango", "m", 1000),
        ];

        sort_archive_items(&mut items, SortMode::NameAsc);

        assert_eq!(items[0].meta.title, "apple");
        assert_eq!(items[1].meta.title, "Mango");
        assert_eq!(items[2].meta.title, "ZEBRA");
    }

    #[test]
    fn test_sort_archive_items_updated_asc() {
        let mut items = vec![
            make_test_item("Mod C", "c", 3000),
            make_test_item("Mod A", "a", 1000),
            make_test_item("Mod B", "b", 2000),
        ];

        sort_archive_items(&mut items, SortMode::UpdatedAsc);

        assert_eq!(items[0].meta.last_updated, 1000);
        assert_eq!(items[1].meta.last_updated, 2000);
        assert_eq!(items[2].meta.last_updated, 3000);
    }

    #[test]
    fn test_sort_archive_items_updated_desc() {
        let mut items = vec![
            make_test_item("Mod A", "a", 1000),
            make_test_item("Mod C", "c", 3000),
            make_test_item("Mod B", "b", 2000),
        ];

        sort_archive_items(&mut items, SortMode::UpdatedDesc);

        assert_eq!(items[0].meta.last_updated, 3000);
        assert_eq!(items[1].meta.last_updated, 2000);
        assert_eq!(items[2].meta.last_updated, 1000);
    }

    #[test]
    fn test_sort_archive_items_tiebreaker_by_dir_name() {
        let mut items = vec![
            make_test_item("Same Name", "zzz", 1000),
            make_test_item("Same Name", "aaa", 1000),
            make_test_item("Same Name", "mmm", 1000),
        ];

        sort_archive_items(&mut items, SortMode::NameAsc);

        // When names are equal, sort by dir_name
        assert_eq!(items[0].dir_name, "aaa");
        assert_eq!(items[1].dir_name, "mmm");
        assert_eq!(items[2].dir_name, "zzz");
    }

    #[test]
    fn test_sort_archive_items_downloads_noop() {
        let mut items = vec![
            make_test_item("Mod B", "b", 1000),
            make_test_item("Mod A", "a", 1000),
        ];

        let original_order: Vec<_> = items.iter().map(|i| i.dir_name.clone()).collect();

        // Downloads sorting is a no-op (handled elsewhere)
        sort_archive_items(&mut items, SortMode::DownloadsAsc);

        let new_order: Vec<_> = items.iter().map(|i| i.dir_name.clone()).collect();
        assert_eq!(original_order, new_order);
    }

    #[test]
    fn test_sort_archive_items_empty() {
        let mut items: Vec<ArchiveModItem> = vec![];
        sort_archive_items(&mut items, SortMode::NameAsc);
        assert!(items.is_empty());
    }

    #[test]
    fn test_sort_archive_items_single() {
        let mut items = vec![make_test_item("Only Mod", "only", 1000)];
        sort_archive_items(&mut items, SortMode::NameAsc);
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].meta.title, "Only Mod");
    }
}
