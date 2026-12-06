"""把 mod 索引里的 description.md 机翻成中文，生成 description.zh.md。

设计要点：
  1. 保护 markdown 结构：图片/链接 URL、行内代码、代码块、HTML 标签先换成占位符，
     翻完再换回来，避免 Google 把 thumbnail.jpg 翻成「缩略图.jpg」。
  2. 按段落分块翻译（空行分隔），单块超长再按句切分，避免超过接口长度限制。
  3. 限流退避：请求间隔 2s，失败指数退避重试，最多 5 次。
  4. 断点续传：已存在 description.zh.md 且比原文新就跳过；--force 强制重翻。

用法:
    python translate_descriptions.py [--index <mods 目录>] [--force] [--limit N]
"""
import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.parse
import urllib.request

API = ("https://translate.googleapis.com/translate_a/single"
       "?client=gtx&sl=en&tl=zh-CN&dt=t&q={}")
MYMEMORY_API = "https://api.mymemory.translated.net/get?q={}&langpair=en|zh-CN"
MYMEMORY_LIMIT = 480
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120"}
# MyMemory 的证书链在本机偶发校验失败，关掉校验（只用于公开翻译接口）
SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE
DELAY = 1.5
MAX_RETRIES = 4
# Google 单次约 5000 字符上限；合并长文能大幅减少请求次数（限流的主要成本）
GOOGLE_LIMIT = 4500
CHUNK_LIMIT = GOOGLE_LIMIT

# 需要原样保留的片段。顺序有讲究：先长结构，再短标记。
PROTECT_PATTERNS = [
    re.compile(r"```.*?```", re.S),          # 代码块
    re.compile(r"`[^`\n]+`"),                # 行内代码
    re.compile(r"!\[[^\]]*\]\([^)]+\)"),     # 图片
    re.compile(r"\[[^\]]*\]\([^)]+\)"),      # 链接
    re.compile(r"<[^>\n]{1,200}>"),          # HTML 标签
    re.compile(r"https?://\S+"),             # 裸 URL
    # 文件名：Balatro mod 的说明里大量出现 .lua/.cpp/.dll，翻了就废了
    re.compile(r"\b[\w\-]+\.(?:lua|cpp|hpp|h|c|dll|so|dylib|json|toml|md|txt|zip|rar|7z|exe|png|jpg|jpeg|webp|ogg|wav|mp3|xml|yaml|yml|cfg|ini)\b",
               re.I),
    # 版本号 / 尺寸 / 百分比，翻了没意义还容易变形
    re.compile(r"\bv?\d+(?:\.\d+){1,3}\b"),
    # @handle
    re.compile(r"@[A-Za-z0-9_.\-]+"),
]

# 不翻译的专有名词。Google 会把 Brainstorm 翻成「头脑风暴」、mod 名翻得面目全非。
# 先换成占位，翻完还原。
GLOSSARY = [
    # mod / 框架名：翻了就完全认不出
    "Steamodded", "Talisman", "Lovely", "Brainstorm", "Immolate",
    "Thunderstore", "Proton", "BMM", "Balatro",
    # 平台
    "Windows", "macOS", "Linux", "Steam",
    # Balatro 术语（单复数都列，正则不猜词形）
    #   Blind→百叶窗  Deck→甲板  Chips→芯片  Mult→乘法  Stake→桩
    "Ante", "Antes", "Blind", "Blinds", "Stake", "Stakes",
    "Deck", "Decks", "Voucher", "Vouchers", "Chips", "Mult",
    "Joker", "Jokers", "Tarot", "Tarots", "Spectral",
]

# 术语修正：翻译后仍可能出现的错译，最后统一替换。
# 依据 BalatroLab 中文数据库的官方译名：
#   Joker=小丑牌 Tarot=塔罗牌 Planet=星球牌 Spectral=幻灵牌
#   Voucher=优惠券 Enhancement=增强牌 Edition=版本 Seal=蜡封
#   Deck=牌组 Poker Hand=牌型 Ante=底注 Blind=盲注
#   Chips=筹码 Mult=倍率 Common=普通 Uncommon=罕见 Rare=稀有
POST_FIX = {
    "头脑风暴": "Brainstorm",
    "巴拉特罗": "Balatro",
    "巴拉特洛": "Balatro",
    "巴拉特罗牌": "Balatro",
    # Google 常把 Ante 翻成「赌注」，官方是「底注」
    "赌注": "底注",
    # Joker 在卡牌语境下应是「小丑牌」，不是「鬼牌」「玩笑」
    "鬼牌": "小丑牌",
    "玩笑牌": "小丑牌",
    # 稀有度
    "不常见": "罕见",
    "共同": "普通",
    # Reroll 统一译成「重掷」（官方术语）
    "重新滚动": "重掷",
    "重新滚": "重掷",
    "超快速重掷": "极速重掷",
    "快速滚动": "快速重掷",
    "自动-Reroll": "自动重掷",
    "自动重新滚动": "自动重掷",
    # 翻译里常见的生硬空格/标点
    "一个dll": "一个 DLL",
    "生成一个dll": "生成一个 DLL",
    # 占位符还原后的重复词（原文 "Tarot cards" → "塔罗牌卡"）
    "塔罗牌卡": "塔罗牌",
    "幻灵牌卡": "幻灵牌",
    "星球牌卡": "星球牌",
    "小丑牌牌": "小丑牌",
    "增强牌卡": "增强牌",
    "优惠券卡": "优惠券",
    # Google 把 Chips 译成「芯片」（电子元件），Balatro 里是「筹码」
    "芯片": "筹码",
    # 官方术语：难度等级是「底注」不是「等级」
    "套新的卡牌": "组新卡牌",
}



def protect(text):
    """把结构片段和专有名词换成 ⟦N⟧ 占位，返回 (文本, 占位表)。"""
    table = []

    def sub(m):
        table.append(m.group(0))
        return f"⟦{len(table) - 1}⟧"

    out = text
    for pat in PROTECT_PATTERNS:
        out = pat.sub(sub, out)

    # 专有名词单独一轮，按长度倒序避免短词先匹配（Steam 吃掉 Steamodded）。
    # 忽略大小写（原文常写 steamodded / blind），单复数在表里分别列，
    # 正则不再猜词形——猜的话 Tarot 会先吃掉 Tarots 的前缀留下一个 s。
    for term in sorted(GLOSSARY, key=len, reverse=True):
        out = re.sub(rf"(?<![A-Za-z0-9]){re.escape(term)}(?![A-Za-z0-9])",
                     sub, out, flags=re.I)

    return out, table


def restore(text, table):
    """占位换回原文。Balatro 术语按官方译名转成中文，其余原样保留。"""
    # 官方译名（依据 BalatroLab 中文数据库）
    TERM_ZH = {
        "blinds": "盲注", "blind": "盲注",
        "jokers": "小丑牌", "joker": "小丑牌",
        "tarot": "塔罗牌", "tarots": "塔罗牌",
        "vouchers": "优惠券", "voucher": "优惠券",
        "decks": "牌组", "deck": "牌组",
        "antes": "底注", "ante": "底注",
        "stakes": "难度", "stake": "难度",
        "chips": "筹码", "mult": "倍率",
        "reroll": "重掷", "rerolls": "重掷",
        "spectral": "幻灵牌",
    }

    def sub(m):
        idx = int(m.group(1))
        if not (0 <= idx < len(table)):
            return m.group(0)
        raw = table[idx]
        # 只把独立的 Balatro 术语换成中文；mod 名/平台名/路径一律保留
        key = raw.lower()
        if key in TERM_ZH:
            return TERM_ZH[key]
        return raw

    out = re.sub(r"⟦(\d+)⟧", sub, text)
    # 兜底：Google 偶尔会把占位符拆开，把残留的 ⟦ N ⟧ 也还原
    out = re.sub(r"⟦\s*(\d+)\s*⟧", sub, out)
    return out


def post_fix(text):
    """翻译后的术语修正。"""
    for wrong, right in POST_FIX.items():
        text = text.replace(wrong, right)
    return text


def fix_markdown(text):
    """修复 Google 翻译破坏的 markdown 结构。

    - 全角 ＃ 还原成半角 #
    - 标题 # 后丢空格：`#标题` → `# 标题`
    - 列表符号后丢空格：`1.内容` → `1. 内容`
    - 中文与占位符还原后的多余空格
    - 连续空行压成两个
    """
    # 全角字符还原（Google 中文输出常把 # * 变成全角）
    text = text.replace("＃", "#").replace("＊", "*").replace("｜", "|")
    # 标题：行首 1-6 个 # 后面紧跟非空格非 #
    text = re.sub(r"^(#{1,6})(?=[^\s#])", r"\1 ", text, flags=re.M)
    # 有序列表：行首（可缩进）数字. 后紧跟非空格
    text = re.sub(r"^(\s*\d+\.)(?=[^\s])", r"\1 ", text, flags=re.M)
    # 无序列表
    text = re.sub(r"^(\s*[-*+])(?=[^\s])", r"\1 ", text, flags=re.M)
    # 引用
    text = re.sub(r"^(\s*>)(?=[^\s])", r"\1 ", text, flags=re.M)
    # 中文之间多余的空格（占位符还原后常见）："50 个 小丑牌" → "50 个小丑牌"
    text = re.sub(r"(?<=[\u4e00-\u9fff])[ \t]+(?=[\u4e00-\u9fff])", "", text)
    # 行内多余空格压成一个（只动空格和制表符，不碰换行）
    text = re.sub(r"[ \t]{2,}", " ", text)
    # 行尾空格
    text = re.sub(r"[ \t]+$", "", text, flags=re.M)
    # 压缩多余空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text



def call_google(text):
    """Google 免费接口。单次上限约 5000 字符，译文质量优于 MyMemory。"""
    url = API.format(urllib.parse.quote(text))
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=45, context=SSL_CTX) as resp:
        data = json.load(resp)
    return "".join(seg[0] for seg in data[0] if seg and seg[0])


def call_mymemory(text):
    """MyMemory 免费接口。国内直连可用，单次上限 500 字符。"""
    if len(text) > MYMEMORY_LIMIT:
        raise ValueError(f"超过 MyMemory {MYMEMORY_LIMIT} 字符上限")
    url = MYMEMORY_API.format(urllib.parse.quote(text))
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=30, context=SSL_CTX) as resp:
        data = json.load(resp)
    if data.get("quotaFinished"):
        raise RuntimeError("MyMemory 免费额度用尽")
    out = (data.get("responseData") or {}).get("translatedText") or ""
    # 接口超额时会把错误信息塞进 translatedText
    if "QUERY LENGTH LIMIT" in out or "MYMEMORY WARNING" in out or "INVALID" in out:
        raise RuntimeError(f"MyMemory 返回异常: {out[:80]}")
    if not out:
        raise RuntimeError("MyMemory 返回空结果")
    return out


# 引擎顺序：Google 优先（译文质量最好），失败降级到 MyMemory。
# Google 需要能访问 google（代理），MyMemory 国内直连。
ENGINES = [
    ("google", call_google),
    ("mymemory", call_mymemory),
]


def translate(text):
    """带退避重试的单块翻译，多引擎自动降级。

    Google 能吃 4500 字符整块；MyMemory 只有 480，
    降级到 MyMemory 时按 480 切开分别翻再拼回去。
    """
    last_err = None
    for attempt in range(MAX_RETRIES):
        for name, fn in ENGINES:
            try:
                if name == "mymemory" and len(text) > MYMEMORY_LIMIT:
                    parts = split_long(text, MYMEMORY_LIMIT)
                    out = []
                    for p in parts:
                        out.append(fn(p))
                        time.sleep(DELAY)
                    return " ".join(out)
                return fn(text)
            except Exception as exc:  # noqa: BLE001
                last_err = f"{name}: {type(exc).__name__} {str(exc)[:60]}"
                continue
        wait = min(3 * (2 ** attempt), 30)
        print(f"      重试 {attempt + 1}/{MAX_RETRIES} ({last_err})，等 {wait}s")
        time.sleep(wait)
    raise RuntimeError(f"翻译失败，超过重试次数（最后错误: {last_err}）")


def split_long(text, limit=CHUNK_LIMIT):
    """超长段落按句子切开，尽量不破坏语义。"""
    if len(text) <= limit:
        return [text]
    parts, buf = [], ""
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if len(buf) + len(sent) + 1 > limit and buf:
            parts.append(buf.strip())
            buf = sent
        else:
            buf = f"{buf} {sent}".strip()
    if buf:
        parts.append(buf.strip())
    return parts


def translate_markdown(src):
    """整篇翻译。

    关键优化：把所有段落合并成尽量少的请求，而不是每段一次请求。
    免费接口的主要成本是请求次数，合并后 5 分钟 → 十几秒。
    段落之间用特殊分隔符，翻完再拆回去。
    """
    protected, table = protect(src)
    blocks = protected.split("\n\n")

    # 不需要翻的块（纯图片/纯符号/无字母）原样保留，其余参与合并
    todo_idx, todo_text = [], []
    for i, block in enumerate(blocks):
        stripped = block.strip()
        if not stripped:
            continue
        if not re.search(r"[A-Za-z]{2,}", re.sub(r"⟦\d+⟧", "", stripped)):
            continue
        todo_idx.append(i)
        todo_text.append(stripped)

    if not todo_text:
        return fix_markdown(post_fix(restore(protected, table)))

    # 用不会被翻译改动的分隔符拼接。
    # 注意：MyMemory 会把 < > 做 HTML 转义，所以分隔符里不能出现尖括号。
    SEP = "\n\n__BMMSEP__\n\n"

    # 分块时**必须**在分隔符边界切，不能按句子切：
    # 按句子切会把 SEP 从中间断开，拼回去时多出分隔符，导致段数失配。
    chunks, buf = [], []
    buf_len = 0
    for i, text in enumerate(todo_text):
        add = len(text) + (len(SEP) if buf else 0)
        if buf and buf_len + add > CHUNK_LIMIT:
            chunks.append(SEP.join(buf))
            buf, buf_len = [text], len(text)
        else:
            buf.append(text)
            buf_len += add
    if buf:
        chunks.append(SEP.join(buf))

    translated_parts = []
    for chunk in chunks:
        translated_parts.append(translate(chunk))
        time.sleep(DELAY)

    translated = SEP.join(translated_parts)
    # 分隔符可能被翻译器加空格/下划线变体，用宽松匹配拆回来
    pieces = re.split(r"_{1,4}\s*BMMSEP\s*_{1,4}", translated)

    # 段数对不上时（分隔符被翻译改动），退化为逐段翻译
    if len(pieces) != len(todo_text):
        print(f"      分隔符失配（{len(pieces)} vs {len(todo_text)}），逐段重翻")
        pieces = []
        for t in todo_text:
            pieces.append(translate(t))
            time.sleep(DELAY)

    out_blocks = list(blocks)
    for i, piece in zip(todo_idx, pieces):
        out_blocks[i] = piece.strip()

    result = "\n\n".join(out_blocks)
    result = restore(result, table)
    result = post_fix(result)
    return fix_markdown(result)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "index", "mods"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    targets = []
    for name in sorted(os.listdir(args.index)):
        d = os.path.join(args.index, name)
        src = os.path.join(d, "description.md")
        if not os.path.isfile(src):
            continue
        dst = os.path.join(d, "description.zh.md")
        if not args.force and os.path.isfile(dst) and os.path.getmtime(dst) >= os.path.getmtime(src):
            continue
        targets.append((name, src, dst))

    if args.limit:
        targets = targets[: args.limit]

    print(f"待翻译 {len(targets)} 个描述文件（间隔 {DELAY}s）")
    done = failed = 0
    for i, (name, src, dst) in enumerate(targets, 1):
        try:
            text = open(src, encoding="utf-8").read()
            if not text.strip():
                continue
            zh = translate_markdown(text)
            with open(dst, "w", encoding="utf-8", newline="") as fh:
                fh.write(zh)
            done += 1
            print(f"[{i}/{len(targets)}] OK  {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[{i}/{len(targets)}] FAIL {name}: {exc}")
            time.sleep(10)

    print(f"\n完成 {done}，失败 {failed}")


if __name__ == "__main__":
    main()
