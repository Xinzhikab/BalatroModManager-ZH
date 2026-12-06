import os, re, json, sys

ROOT = r"C:\\Users\\MrLin\\Documents\\BalatroModManager-ZH\\src\\bmm-fork\\src"

TEXT_NODE = re.compile(r">([^<>{}\n]{3,80})<")
ATTR = re.compile(r'\b(placeholder|title|aria-label|label|alt)="([^"{}]{3,80})"')
QUOTED = re.compile(r'"([A-Z][A-Za-z0-9 ,.\-\+\'&:!?()]{3,70})"')

def scan(path):
    out = []
    try:
        src = open(path, encoding="utf-8").read()
    except (OSError, UnicodeDecodeError):
        return out
    for m in TEXT_NODE.finditer(src):
        t = m.group(1).strip()
        if t and re.search(r"[A-Za-z]", t):
            out.append(("text", t))
    for m in ATTR.finditer(src):
        out.append((m.group(1), m.group(2).strip()))
    return out

results = {}
for dirpath, _, files in os.walk(ROOT):
    for fn in files:
        if not fn.endswith((".svelte", ".ts")):
            continue
        p = os.path.join(dirpath, fn)
        rel = os.path.relpath(p, ROOT)
        items = scan(p)
        if items:
            results[rel] = items

total = sum(len(v) for v in results.values())
print(f"files with text: {len(results)}  occurrences: {total}")

# 去重统计所有字符串
allstr = {}
for rel, items in results.items():
    for kind, s in items:
        allstr.setdefault(s, 0)
        allstr[s] += 1

print(f"unique strings: {len(allstr)}")
with open(r"C:\\Users\\MrLin\\Documents\\BalatroModManager-ZH\\docs\\zh-CN-source-strings.json", "w", encoding="utf-8") as fh:
    json.dump(sorted(allstr.keys()), fh, ensure_ascii=False, indent=1)
print("written strings.json")

