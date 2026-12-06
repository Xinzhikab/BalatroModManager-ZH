"""把中文映射应用到 BMM 前端源码（v2，更稳）。

策略：先把 <script> / <style> 区域整段遮掉，再对剩下的模板部分做
「位于 > 与 < 之间的纯文本」替换，这样能覆盖：

    <h2>Settings</h2>
    <button ...\n        >Cancel</button\n        >
    Total backup size: <span>...</span>   ← 前缀文本

同时替换 placeholder / title / aria-label / alt 属性值。

用法: python apply_zh.py <src 根目录> <zh.json> [--dry]
"""
import json
import os
import re
import sys

PROTECTED = re.compile(r"(<script\b.*?</script\s*>|<style\b.*?</style\s*>)", re.S | re.I)
TEXT = re.compile(r"(?<=>)([^<>]+?)(?=<)")
ATTR = re.compile(r'\b(placeholder|title|aria-label|alt)="([^"{}]{2,200})"')
SKIP_TAGS = {"script", "style", "pre", "code", "textarea"}


def norm(s):
    return re.sub(r"\s+", " ", s).strip()


def mask(src):
    """把 script/style 换成等长占位，保持偏移不变。"""
    return PROTECTED.sub(lambda m: "\x00" * len(m.group(0)), src)


def apply_file(path, mapping, dry):
    try:
        src = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return 0

    hits = 0
    masked = mask(src)

    # 收集需要替换的区间（倒序替换，避免偏移错乱）
    edits = []
    for m in TEXT.finditer(masked):
        raw = m.group(1)
        key = norm(raw)
        if not key or key not in mapping:
            continue
        # 保留原文前后的空白
        lead = raw[: len(raw) - len(raw.lstrip())]
        trail = raw[len(raw.rstrip()):]
        edits.append((m.start(1), m.end(1), f"{lead}{mapping[key]}{trail}"))

    for m in ATTR.finditer(masked):
        key = norm(m.group(2))
        if key in mapping:
            edits.append((m.start(2), m.end(2), mapping[key]))

    if not edits:
        return 0

    out = src
    for start, end, repl in sorted(edits, key=lambda e: -e[0]):
        out = out[:start] + repl + out[end:]
        hits += 1

    if not dry and out != src:
        open(path, "w", encoding="utf-8", newline="").write(out)
    return hits


def main():
    root, zh_path = sys.argv[1], sys.argv[2]
    dry = "--dry" in sys.argv
    mapping = json.load(open(zh_path, encoding="utf-8"))

    total = 0
    touched = []
    for dirpath, _, files in os.walk(root):
        for fn in sorted(files):
            if not fn.endswith((".svelte", ".ts")):
                continue
            p = os.path.join(dirpath, fn)
            n = apply_file(p, mapping, dry)
            if n:
                total += n
                touched.append((os.path.relpath(p, root).replace("\\", "/"), n))

    for rel, n in touched:
        print(f"  {rel}: {n}")
    print(f"\n{'[dry] ' if dry else ''}replaced {total} occurrences in {len(touched)} files")


if __name__ == "__main__":
    main()
