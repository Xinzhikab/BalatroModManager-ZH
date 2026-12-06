"""对已译好的 description.zh.md 做批量术语修正，不需要重新请求翻译接口。

适用场景：发现术语表遗漏，但 404 篇已经译完，重翻成本太高。
直接对现有译文做字符串替换。

用法:
    python fix_terms.py [--index <mods>] [--dry]
"""
import argparse
import os
import sys

# 与 translate_descriptions.POST_FIX 保持同步
FIXES = {
    "塔罗牌卡": "塔罗牌",
    "幻灵牌卡": "幻灵牌",
    "星球牌卡": "星球牌",
    "小丑牌牌": "小丑牌",
    "增强牌卡": "增强牌",
    "优惠券卡": "优惠券",
    "芯片": "筹码",
    "百叶窗": "盲注",
    "甲板": "牌组",
    "蒸汽熏制": "Steamodded",
    "头脑风暴": "Brainstorm",
    "赌注": "底注",
    "鬼牌": "小丑牌",
    "玩笑牌": "小丑牌",
    "不常见": "罕见",
    "重新滚动": "重掷",
    "重新滚": "重掷",
    "快速滚动": "快速重掷",
    "自动重新滚动": "自动重掷",
    "一个dll": "一个 DLL",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "index", "mods"))
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    touched = 0
    total_repl = 0
    for name in sorted(os.listdir(args.index)):
        p = os.path.join(args.index, name, "description.zh.md")
        if not os.path.isfile(p):
            continue
        try:
            text = open(p, encoding="utf-8").read()
        except OSError:
            continue
        orig = text
        n = 0
        for wrong, right in FIXES.items():
            if wrong in text:
                n += text.count(wrong)
                text = text.replace(wrong, right)
        if text != orig:
            touched += 1
            total_repl += n
            if not args.dry:
                with open(p, "w", encoding="utf-8", newline="") as fh:
                    fh.write(text)
            print(f"  {name}: {n} 处")

    print(f"\n{'[dry] ' if args.dry else ''}修正 {total_repl} 处，涉及 {touched} 个文件")


if __name__ == "__main__":
    main()
