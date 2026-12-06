import os, re, json, collections

ROOT = r"C:\Users\MrLin\Documents\BalatroModManager-ZH\src\bmm-fork\src"
# 抓任何元素文本节点（不限首字母大写），跳过纯符号/数字
NODE = re.compile(r">(\s*)([^<>{}][^<>{}]{0,200}?)(\s*)<", re.S)
SKIP_TAGS = {"script", "style", "pre", "code", "textarea"}

freq = collections.Counter()
where = collections.defaultdict(list)
for dirpath, _, files in os.walk(ROOT):
    for fn in files:
        if not fn.endswith(".svelte"):
            continue
        p = os.path.join(dirpath, fn)
        src = open(p, encoding="utf-8").read()
        # 只扫 <template> 部分（script 之后）
        for m in NODE.finditer(src):
            t = re.sub(r"\s+", " ", m.group(2)).strip()
            if not t or len(t) < 2:
                continue
            if not re.search(r"[A-Za-z]", t):
                continue
            if t.startswith(("{", "/", "&")) or "=" in t:
                continue
            freq[t] += 1
            where[t].append(os.path.relpath(p, ROOT).replace("\\", "/"))

zh = json.load(open(r"C:\Users\MrLin\Documents\BalatroModManager-ZH\docs\zh-CN.json", encoding="utf-8"))
missing = [(t, c) for t, c in freq.items() if t not in zh]
missing.sort(key=lambda x: -x[1])
print(f"all text nodes unique={len(freq)}  not-in-zh={len(missing)}")
for t, c in missing:
    print(f"{c:3d}  {t!r:70s} {where[t][0]}")
