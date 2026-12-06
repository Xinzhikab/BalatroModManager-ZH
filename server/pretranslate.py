"""按需翻译：只预翻「重要」的 mod，其余在用户点开时实时翻。

「重要」的定义（任一满足即预翻）：
  1. 在索引里带 last-updated（说明是被主动维护/更新过的）
  2. 简介较长（>= 300 字符，内容值得读）
  3. 属于热门类别（Content / Joker / Quality of Life）
其余短简介（一句话那种）不预翻——用户点开时 BMI 服务器会实时翻。

用法:
    python pretlanslate.py [--index <mods>] [--top N] [--dry]
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from translate_descriptions import translate_markdown  # noqa: E402

HOT_CATEGORIES = {"Content", "Joker", "Quality of Life"}
LONG_DESC = 300


def score(meta, desc):
    """重要性打分，用来排序和筛选。

    索引里没有下载量数据，用「最近更新 + 简介长度 + 热门类别」近似热度。
    """
    s = 0
    # 最近更新是热度最强的信号：last-updated 是 unix 时间戳，
    # 按「距今多少天」给分，越新越高（最多 20 分）。
    lu = meta.get("last-updated") or 0
    if lu:
        import time
        days = max(0, (time.time() - lu) / 86400)
        if days <= 7:
            s += 20
        elif days <= 30:
            s += 15
        elif days <= 90:
            s += 10
        elif days <= 365:
            s += 5
        else:
            s += 2
    if len(desc) >= LONG_DESC:
        s += 5
    cats = set(meta.get("categories") or [])
    if cats & HOT_CATEGORIES:
        s += 3
    if meta.get("requires-steamodded"):
        s += 1
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "index", "mods"))
    ap.add_argument("--top", type=int, default=80, help="最多预翻多少个")
    ap.add_argument("--min-score", type=int, default=5)
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    cands = []
    for name in sorted(os.listdir(args.index)):
        d = os.path.join(args.index, name)
        mp = os.path.join(d, "meta.json")
        dp = os.path.join(d, "description.md")
        if not (os.path.isfile(mp) and os.path.isfile(dp)):
            continue
        try:
            meta = json.load(open(mp, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        try:
            desc = open(dp, encoding="utf-8").read()
        except OSError:
            continue
        if not desc.strip():
            continue
        sc = score(meta, desc)
        if sc >= args.min_score:
            cands.append((sc, name, d, desc))

    # 分数高的先翻
    cands.sort(key=lambda x: (-x[0], x[1]))
    selected = cands[: args.top]

    print(f"候选 {len(cands)} 个（分数 >= {args.min_score}），本次预翻 {len(selected)} 个")
    if args.dry:
        for sc, name, _, desc in selected[:20]:
            print(f"  [{sc:2d}] {name}  ({len(desc)} 字符)")
        print("  ...")
        return

    done = failed = 0
    for i, (sc, name, d, desc) in enumerate(selected, 1):
        dst = os.path.join(d, "description.zh.md")
        if os.path.isfile(dst):
            continue
        try:
            zh = translate_markdown(desc)
            with open(dst, "w", encoding="utf-8", newline="") as fh:
                fh.write(zh)
            done += 1
            print(f"[{i}/{len(selected)}] OK  [{sc:2d}] {name}")
        except Exception as exc:  # noqa: BLE001
            failed += 1
            print(f"[{i}/{len(selected)}] FAIL {name}: {exc}")

    print(f"\n预翻完成 {done}，失败 {failed}")


if __name__ == "__main__":
    main()
