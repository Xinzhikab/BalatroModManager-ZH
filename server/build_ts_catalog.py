"""把 Thunderstore 的 Balatro 包索引转换成 BMM 可用的 catalog.json。

Thunderstore API 质量远好于 awesome-list：
  - 有真实版本号、下载地址、缩略图、下载量、依赖列表
  - 描述虽短（中位 64 字符），但正好适合机翻

数据源:
    https://thunderstore.io/c/balatro/api/v1/package/

用法:
    python build_ts_catalog.py [--src <json>] [--out <catalog.json>] [--translate]

    --translate  顺带把描述翻成中文（写入 ts_zh_cache.json，可断点续传）
"""
import argparse
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Thunderstore 分类 -> BMM 的 7 个分类（Category enum）
# Content=0 Joker=1 QualityOfLife=2 Technical=3 Miscellaneous=4 ResourcePacks=5 API=6
CATEGORY_MAP = {
    "Content Mods": ["Content"],
    "New Mechanics": ["Content"],
    "Gameplay Tweaks": ["Content"],
    "Mods": ["Content"],
    "Quality of Life": ["Quality of Life"],
    "Tools": ["Technical"],
    "Libraries": ["API"],
    "Textures": ["Resource Packs"],
    "Audio": ["Resource Packs"],
    "Text Changes": ["Miscellaneous"],
    "Translation": ["Miscellaneous"],
    "Misc": ["Miscellaneous"],
    "Modpacks": ["Miscellaneous"],
    "AI Generated": ["Miscellaneous"],
}

# BMM 只认这 8 个字面值（前端 categoryLabels 的 key）
VALID = {"Content", "Joker", "Quality of Life", "Technical",
         "Miscellaneous", "Resource Packs", "API", "Extension"}


def to_categories(ts_cats):
    """Thunderstore 分类列表 -> BMM 分类列表。"""
    out = []
    for c in ts_cats:
        for mapped in CATEGORY_MAP.get(c, []):
            if mapped in VALID and mapped not in out:
                out.append(mapped)
    # Joker 是 Content 的子类，名字里带 joker 的额外标一下
    return out or ["Miscellaneous"]


def is_joker_pack(pkg):
    """名字或描述里提到 joker 的，额外打 Joker 标。"""
    text = (pkg["name"] + " " + pkg["versions"][0].get("description", "")).lower()
    return "joker" in text


def to_catalog(packages, zh_cache=None):
    """Thunderstore 包列表 -> BMM ArchiveModItem 列表。"""
    zh_cache = zh_cache or {}
    out = []

    for pkg in packages:
        if not pkg.get("versions"):
            continue
        # 跳过已弃用和 NSFW
        if pkg.get("is_deprecated"):
            continue
        if pkg.get("has_nsfw_content"):
            continue

        v = pkg["versions"][0]
        owner, name = pkg["owner"], pkg["name"]
        dir_name = f"{owner}-{name}"

        cats = to_categories(pkg.get("categories") or [])
        if is_joker_pack(pkg) and "Joker" not in cats:
            cats = cats + ["Joker"]

        desc_en = (v.get("description") or "").strip()
        desc = zh_cache.get(desc_en, desc_en)

        # 依赖：Thunderstore 用 "Owner-Package-1.2.3" 形式
        deps = []
        for d in v.get("dependencies") or []:
            # 去掉版本号尾部
            m = re.match(r"^(.+?)-\d+\.\d+\.\d+", d)
            deps.append(m.group(1) if m else d)

        out.append({
            "dir_name": dir_name,
            "display_name": name,
            "meta": {
                "requires-steamodded": True,
                "requires-talisman": any("talisman" in d.lower() for d in deps),
                "categories": cats,
                "author": owner,
                "repo": pkg.get("package_url") or "",
                "title": name,
                "downloadURL": v.get("download_url") or "",
                "folderName": "",
                "version": v.get("version_number") or "",
                "automatic-version-check": False,
                # Thunderstore 的 date_updated 是 ISO 字符串，转成 unix 秒
                "last-updated": _iso_to_unix(pkg.get("date_updated")),
                "downloads": v.get("downloads") or 0,
                "dependencies": deps,
            },
            "description": desc,
            "image_url": v.get("icon") or "",
            "has_thumbnail": bool(v.get("icon")),
        })

    return out


def _iso_to_unix(s):
    if not s:
        return 0
    try:
        from datetime import datetime, timezone
        # 形如 2026-11-24T12:34:56.789012Z
        s2 = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s2)
        return int(dt.timestamp())
    except (ValueError, TypeError):
        return 0


def translate_descriptions(catalog, cache_path):
    """把英文短描述翻成中文，带缓存。"""
    from translate_descriptions import translate

    cache = {}
    if os.path.isfile(cache_path):
        try:
            cache = json.load(open(cache_path, encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            cache = {}

    todo = []
    for it in catalog:
        en = it["description"]
        if not en or en in cache:
            continue
        # 已经很短或纯 ASCII 代号的不翻
        if len(en) < 4:
            continue
        todo.append(en)

    # 去重
    todo = sorted(set(todo))
    print(f"待翻译描述 {len(todo)} 条（已有缓存 {len(cache)} 条）")

    for i, en in enumerate(todo, 1):
        try:
            zh = translate(en).strip()
            zh = re.sub(r"\s+", " ", zh)
            cache[en] = zh or en
            if i % 10 == 0 or i == len(todo):
                with open(cache_path, "w", encoding="utf-8") as fh:
                    json.dump(cache, fh, ensure_ascii=False, indent=1)
                print(f"  [{i}/{len(todo)}] {en[:50]} -> {cache[en][:50]}")
        except Exception as exc:  # noqa: BLE001
            print(f"  [{i}/{len(todo)}] 失败: {exc}")
            cache[en] = en
        time.sleep(1.2)

    with open(cache_path, "w", encoding="utf-8") as fh:
        json.dump(cache, fh, ensure_ascii=False, indent=1)

    # 回填
    for it in catalog:
        it["description"] = cache.get(it["description"], it["description"])
    return catalog


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(base, "ts_balatro.json"))
    ap.add_argument("--out", default=os.path.join(base, "catalog.json"))
    ap.add_argument("--zh-cache", default=os.path.join(base, "ts_zh_cache.json"))
    ap.add_argument("--translate", action="store_true")
    args = ap.parse_args()

    packages = json.load(open(args.src, encoding="utf-8"))
    print(f"Thunderstore 包数: {len(packages)}")

    catalog = to_catalog(packages)
    print(f"转换后: {len(catalog)} 个（已排除弃用/NSFW）")

    if args.translate:
        catalog = translate_descriptions(catalog, args.zh_cache)

    from collections import Counter
    dist = Counter(c for it in catalog for c in it["meta"]["categories"])
    print("\nBMM 分类分布:")
    for c, n in dist.most_common():
        print(f"  {n:4d}  {c}")

    out = {
        "generated_at": int(time.time()),
        "source": "thunderstore.io/c/balatro",
        "items": catalog,
    }
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    print(f"\n写出 {args.out}  ({os.path.getsize(args.out)/1024:.0f} KB)")


if __name__ == "__main__":
    main()
