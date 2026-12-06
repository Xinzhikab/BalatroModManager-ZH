"""生成 BMM 本地 mod 目录 JSON，彻底替代 BMI HTTP 服务器。

产物：一个 catalog.json，格式与 BMM 的 ArchiveModItem 一致，
Rust 端直接读文件，不需要任何后台进程。

字段对应关系（ArchiveModItem）：
    dir_name    -> 唯一 id（Author@Mod 形式，同时是安装状态键）
    meta        -> ModMeta（title/author/version/...）
    description -> 中文简介（读 description.zh.md，没有则英文）
    image_url   -> 缩略图路径（file:// 或空）
    has_thumbnail

额外加了 display_name（中文标题），前端渲染时用，title 保持原文当逻辑键。

用法:
    python build_catalog.py [--index <mods>] [--out <catalog.json>]
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from translate_descriptions import translate  # noqa: E402

# 标题不需要翻译的词：已经是专有名词或品牌名
SKIP_TITLE_TERMS = {
    "Balatro", "Steamodded", "Talisman", "Lovely", "BMM",
    "Pokermon", "Brainstorm", "Immolate", "Maximus", "Malverk",
    "Cryptid", "Showdown", "Multiplayer", "Rebalatro",
}


def has_translatable(text: str) -> bool:
    """纯 ASCII 品牌名/代号不值得翻，翻了反而认不出。"""
    if not re.search(r"[A-Za-z]{3,}", text):
        return False
    # 全大写代号、驼峰代号、带数字的版本名跳过
    if re.fullmatch(r"[A-Z0-9_\-\.!']+", text):
        return False
    words = re.findall(r"[A-Za-z]{2,}", text)
    # 只有一个词且是已知专有名词，跳过
    if len(words) == 1 and words[0] in SKIP_TITLE_TERMS:
        return False
    return True


def translate_title(title: str) -> str:
    """翻译单个标题。失败返回原文。"""
    if not has_translatable(title):
        return title
    try:
        zh = translate(title).strip()
        # 译文里如果还带着大量英文，说明基本没翻动，保留原文更安全
        zh = re.sub(r"\s+", " ", zh)
        if not zh or zh == title:
            return title
        return zh
    except Exception as exc:  # noqa: BLE001
        print(f"    标题翻译失败 {title!r}: {exc}")
        return title


def build(index_dir: str, out_path: str, cache_path: str):
    # 标题译文缓存，避免重跑时重复请求
    cache = {}
    if os.path.isfile(cache_path):
        try:
            cache = json.load(open(cache_path, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}

    items = []
    names = sorted(os.listdir(index_dir))
    print(f"共 {len(names)} 个目录")

    for i, name in enumerate(names, 1):
        mod_dir = os.path.join(index_dir, name)
        meta_path = os.path.join(mod_dir, "meta.json")
        if not os.path.isfile(meta_path):
            continue
        try:
            meta = json.load(open(meta_path, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue

        title = meta.get("title") or name.split("@")[-1]

        # 简介：中文优先
        desc = ""
        zh_path = os.path.join(mod_dir, "description.zh.md")
        en_path = os.path.join(mod_dir, "description.md")
        for p in (zh_path, en_path):
            if os.path.isfile(p):
                try:
                    desc = open(p, encoding="utf-8").read().strip()
                    if desc:
                        break
                except OSError:
                    pass

        # 标题译文（带缓存）
        if title in cache:
            display = cache[title]
        else:
            display = translate_title(title)
            cache[title] = display
            if display != title:
                print(f"[{i}/{len(names)}] {title} -> {display}")
                # 边跑边存，中断不丢进度
                with open(cache_path, "w", encoding="utf-8") as fh:
                    json.dump(cache, fh, ensure_ascii=False, indent=1)
            time.sleep(1.2)

        has_thumb = os.path.isfile(os.path.join(mod_dir, "thumbnail.jpg"))

        items.append({
            "dir_name": name,
            "display_name": display,
            "meta": {
                "requires-steamodded": bool(meta.get("requires-steamodded")),
                "requires-talisman": bool(meta.get("requires-talisman")),
                "categories": meta.get("categories") or ["Miscellaneous"],
                "author": meta.get("author") or "Unknown",
                "repo": meta.get("repo") or "",
                "title": title,
                "downloadURL": meta.get("downloadURL") or "",
                "folderName": meta.get("folderName") or "",
                "version": str(meta.get("version") or ""),
                "automatic-version-check": bool(meta.get("automatic-version-check")),
                "last-updated": meta.get("last-updated") or 0,
            },
            "description": desc,
            "image_url": f"thumbnails/{name}.jpg" if has_thumb else "",
            "has_thumbnail": has_thumb,
        })

    catalog = {"generated_at": int(time.time()), "items": items}
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(catalog, fh, ensure_ascii=False, indent=1)

    print(f"\n写出 {out_path}")
    print(f"  {len(items)} 个 mod，{os.path.getsize(out_path)/1024:.0f} KB")
    translated = sum(1 for it in items if it["display_name"] != it["meta"]["title"])
    print(f"  标题已译 {translated} / {len(items)}")


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--index", default=os.path.join(base, "index", "mods"))
    ap.add_argument("--out", default=os.path.join(base, "catalog.json"))
    ap.add_argument("--cache", default=os.path.join(base, "title_cache.json"))
    args = ap.parse_args()
    build(args.index, args.out, args.cache)


if __name__ == "__main__":
    main()
