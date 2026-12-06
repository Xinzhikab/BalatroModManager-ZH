"""在 BMM 前端的 font-family 声明里插入 FusionPixel 像素中文字体。

M6X11 没有中日韩字形，字体栈里必须补一个中文像素字体，
否则中文会掉到系统宋体/雅黑，和像素英文风格割裂。

用法: python patch_fonts.py <src 根目录>
"""
import os
import re
import sys

# 按长度倒序，先匹配最长的形式
REPLACEMENTS = [
    ('font-family: "M6X11", sans-serif;', 'font-family: "M6X11", "FusionPixel", sans-serif;'),
    ('font-family: "M6X11", monospace;', 'font-family: "M6X11", "FusionPixel", monospace;'),
    ('font-family: "M6X11";', 'font-family: "M6X11", "FusionPixel", sans-serif;'),
    ('font-family: M6X11, sans-serif;', 'font-family: "M6X11", "FusionPixel", sans-serif;'),
    ('font-family: "M6X11", Arial, sans-serif;', 'font-family: "M6X11", "FusionPixel", sans-serif;'),
]


def main():
    root = sys.argv[1]
    total = 0
    touched = []
    for dirpath, _, files in os.walk(root):
        for fn in sorted(files):
            if not fn.endswith((".svelte", ".css")):
                continue
            p = os.path.join(dirpath, fn)
            try:
                src = open(p, encoding="utf-8").read()
            except (OSError, UnicodeDecodeError):
                continue
            orig = src
            n = 0
            for old, new in REPLACEMENTS:
                if old in src:
                    n += src.count(old)
                    src = src.replace(old, new)
            if src != orig:
                open(p, "w", encoding="utf-8", newline="").write(src)
                total += n
                touched.append((os.path.relpath(p, root).replace("\\", "/"), n))

    for rel, n in touched:
        print(f"  {rel}: {n}")
    print(f"\npadded {total} font-family declarations in {len(touched)} files")


if __name__ == "__main__":
    main()
