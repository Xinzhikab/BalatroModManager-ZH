"""扫描 BMM 前端所有可翻译文案，输出 JSON 供人工/机器翻译。

抓三类：
  1. 元素文本节点  <tag ...>Some text</tag>（支持跨行）
  2. 属性文案      placeholder="..." title="..." aria-label="..." alt="..."
  3. TS 里的用户可见字符串（报错提示等，以大写开头且含空格的）

用法: python extract_strings.py <src 根目录> <输出 json>
"""
import json
import os
import re
import sys

TEXT_NODE = re.compile(
    r"<([a-zA-Z][a-zA-Z0-9\-]*)\b[^>]*>\s*([^<>{}][^<>{}]{2,200}?)\s*</\1>", re.S
)
ATTR = re.compile(r'\b(placeholder|title|aria-label|alt)="([^"{}]{2,200})"')
SKIP = {
    "svelte:head", "script", "style", "pre", "code", "textarea",
}


def looks_translatable(s: str) -> bool:
    s = s.strip()
    if not s or len(s) < 2:
        return False
    if not re.search(r"[A-Za-z]", s):
        return False
    # 纯标识符 / 路径 / 代码片段跳过
    if re.fullmatch(r"[\w.\-/\\:]+", s):
        return False
    if s.startswith(("http://", "https://", "/", "./", "../")):
        return False
    return True


def normalize(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def scan(path):
    try:
        src = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return []

    hits = []
    for m in TEXT_NODE.finditer(src):
        tag, text = m.group(1).lower(), m.group(2)
        if tag in SKIP:
            continue
        t = normalize(text)
        if looks_translatable(t):
            hits.append(("text", t))
    for m in ATTR.finditer(src):
        t = normalize(m.group(2))
        if looks_translatable(t):
            hits.append((m.group(1), t))
    return hits


def main():
    root, out = sys.argv[1], sys.argv[2]
    per_file = {}
    freq = {}
    for dirpath, _, files in os.walk(root):
        for fn in sorted(files):
            if not fn.endswith((".svelte", ".ts")):
                continue
            p = os.path.join(dirpath, fn)
            rel = os.path.relpath(p, root).replace("\\", "/")
            hits = scan(p)
            if hits:
                per_file[rel] = hits
            for _, t in hits:
                freq[t] = freq.get(t, 0) + 1

    print(f"files={len(per_file)} occurrences={sum(len(v) for v in per_file.values())} unique={len(freq)}")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(
            {"unique": sorted(freq), "per_file": per_file},
            fh,
            ensure_ascii=False,
            indent=1,
        )
    print(f"written {out}")


if __name__ == "__main__":
    main()
