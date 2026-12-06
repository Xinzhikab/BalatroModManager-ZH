"""把 jie65535/awesome-balatro 的 README 解析成 BMM 可用的 catalog.json。

awesome-balatro 是一个 awesome-list：单个 README.md，按「章节 + 列表项」组织。
没有版本号、下载地址、缩略图，但**中文分支的描述本身就是中文**，不需要机翻。

条目格式：
    - [Name](url) - 描述. by [@author](author_url) <img src="...">

解析策略：
  1. 用 ## / ### 标题切章节，章节名映射成 BMM 的 categories
  2. 用 `- [` 开头的行切条目
  3. 从条目里抠出：名称、链接、描述、作者
  4. 只保留有 GitHub 仓库链接的条目（BMM 需要 downloadURL 才能装）
  5. 生成 dir_name = "Author@Repo"，与 BMM 的安装状态键格式一致

用法:
    python build_awesome_catalog.py [--src <README.md>] [--out <catalog.json>]
"""
import argparse
import json
import os
import re
import sys

# 章节名 -> BMM 的 categories（BMM 只认这 8 个）
# 英文分支和中文分支的章节名都要覆盖
SECTION_CATEGORY = {
    # --- 英文分支 ---
    "api": ["API"],
    "blinds": ["Content"],
    "challenges": ["Content"],
    "collections": ["Content"],
    "consumable cards": ["Content"],
    "decks": ["Content"],
    "enhancements": ["Content"],
    "functionality": ["Quality of Life"],
    "functional": ["Quality of Life"],
    "gui": ["Quality of Life"],
    "jokers": ["Content", "Joker"],
    "seals": ["Content"],
    "suits": ["Content"],
    "tags": ["Content"],
    "textures": ["Resource Packs"],
    "translates": ["Miscellaneous"],
    "vouchers": ["Content"],
    "utils": ["Technical"],
    "miscellaneous": ["Miscellaneous"],
    "planets": ["Content"],
    "spectrals": ["Content"],
    "tarots": ["Content"],
    "boosters": ["Content"],
    # --- 中文分支 ---
    "接口": ["API"],
    "盲注": ["Content"],
    "挑战": ["Content"],
    "合集": ["Content"],
    "消耗卡": ["Content"],
    "牌组": ["Content"],
    "增强": ["Content"],
    "功能": ["Quality of Life"],
    "界面": ["Quality of Life"],
    "小丑": ["Content", "Joker"],
    "蜡封": ["Content"],
    "花色": ["Content"],
    "标签": ["Content"],
    "纹理": ["Resource Packs"],
    "翻译": ["Miscellaneous"],
    "代金券": ["Content"],
    "工具": ["Technical"],
    "杂项": ["Miscellaneous"],
    "星球": ["Content"],
    "幻灵": ["Content"],
    "塔罗": ["Content"],
    "补充包": ["Content"],
}

# 这些章节不是可安装的 mod，跳过（比对时用「包含」）
SKIP_SECTIONS = {"table of contents", "目录", "resources", "资源", "工具", "tools",
                 "模组加载器", "mod loaders"}


ITEM = re.compile(r"^-\s+\[([^\]]+)\]\(([^)]+)\)\s*(?:-\s*)?(.*)$")
AUTHOR = re.compile(r"by\s+\[?@?([\w\-\.]+)\]?(?:\(([^)]+)\))?\s*$")
AUTHOR_BACKTICK = re.compile(r"by\s+`@?([\w\-\.\s:]+)`")
GITHUB_REPO = re.compile(r"^https?://github\.com/([\w\-\.]+)/([\w\-\.]+)/?$")


def parse(readme_path):
    text = open(readme_path, encoding="utf-8").read()
    lines = text.splitlines()

    items = []
    section = ""
    subsection = ""
    in_fence = False

    for raw in lines:
        line = raw.rstrip()

        # 跳过代码块
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        # 标题：## 一级章节 / ### 二级章节
        m = re.match(r"^(#{2,3})\s+(.*)$", line)
        if m:
            raw_title = m.group(2)
            # 先去掉 markdown 链接，避免 "模组 (依赖 [**Steamodded**](url))"
            # 被括号清理切成 "模组 )" 这种残片
            raw_title = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", raw_title)
            title = re.sub(r"[*_`]", "", raw_title)
            # 去掉括号说明，但只在括号完整配对时去掉
            title = re.sub(r"[（(][^（()）]*[)）]", "", title)
            title = re.sub(r"\s+", " ", title).strip()
            if len(m.group(1)) == 2:
                section = title
                subsection = ""
            else:
                subsection = title
            continue

        if not line.startswith("- ["):
            continue

        m = ITEM.match(line)
        if not m:
            continue
        name, url, rest = m.group(1).strip(), m.group(2).strip(), m.group(3)

        # 去掉 markdown 强调和徽章
        rest = re.sub(r"<img[^>]*>", "", rest)
        rest = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", rest)
        rest = re.sub(r"\s+", " ", rest).strip()

        # 作者
        author = ""
        am = AUTHOR.search(rest)
        if am:
            author = am.group(1)
            rest = rest[: am.start()].strip()
        else:
            am = AUTHOR_BACKTICK.search(rest)
            if am:
                author = am.group(1).strip()
                rest = rest[: am.start()].strip()

        desc = rest.rstrip(" .，。").strip()
        if not desc:
            desc = name

        # 章节归类
        cat_key = (subsection or section).lower().strip()
        # 跳过非 mod 章节（工具、资源、加载器、目录）
        if any(s in (subsection or section).lower() for s in SKIP_SECTIONS):
            continue
        categories = SECTION_CATEGORY.get(cat_key) or ["Miscellaneous"]

        # 需要 Steamodded / Talisman 的章节标记
        sec_lower = section.lower()
        requires_steamodded = "steamodded" in sec_lower or "依赖" in sec_lower
        requires_talisman = "talisman" in sec_lower or "护身符" in sec_lower

        items.append({
            "name": name,
            "url": url,
            "author": author,
            "desc": desc,
            "categories": categories,
            "section": f"{section} / {subsection}" if subsection else section,
            "requires_steamodded": requires_steamodded,
            "requires_talisman": requires_talisman,
        })

    return items


def to_catalog(items):
    """转成 BMM 的 ArchiveModItem 结构。"""
    out = []
    seen = set()

    for it in items:
        m = GITHUB_REPO.match(it["url"])
        if not m:
            continue
        owner, repo = m.group(1), m.group(2)
        # 排除指向 .github 或非仓库路径的
        if repo.endswith(".github.io") or repo in ("", "."):
            continue

        dir_name = f"{owner}@{repo}"
        if dir_name.lower() in seen:
            continue
        seen.add(dir_name.lower())

        out.append({
            "dir_name": dir_name,
            "display_name": it["name"],
            "meta": {
                "requires-steamodded": it["requires_steamodded"],
                "requires-talisman": it["requires_talisman"],
                "categories": it["categories"],
                "author": it["author"] or owner,
                "repo": it["url"],
                "title": it["name"],
                # awesome-list 没有 Release 资产信息，留空让用户走仓库页
                "downloadURL": f"{it['url']}/archive/refs/heads/main.zip",
                "folderName": "",
                "version": "",
                "automatic-version-check": False,
                "last-updated": 0,
            },
            "description": it["desc"],
            "image_url": "",
            "has_thumbnail": False,
        })

    return out


def main():
    base = os.path.dirname(os.path.abspath(__file__))
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=os.path.join(base, "awesome_zh.md"))
    ap.add_argument("--out", default=os.path.join(base, "catalog.json"))
    args = ap.parse_args()

    items = parse(args.src)
    print(f"解析出 {len(items)} 条")

    catalog_items = to_catalog(items)
    print(f"转成 catalog: {len(catalog_items)} 条（有 GitHub 仓库链接的）")

    # 章节分布
    from collections import Counter
    dist = Counter(it["section"] for it in items)
    print("\n章节分布（前 15）:")
    for sec, n in dist.most_common(15):
        print(f"  {n:4d}  {sec}")

    catalog = {"generated_at": 0, "source": "jie65535/awesome-balatro", "items": catalog_items}
    with open(args.out, "w", encoding="utf-8") as fh:
        json.dump(catalog, fh, ensure_ascii=False, indent=1)
    print(f"\n写出 {args.out}  ({os.path.getsize(args.out)/1024:.0f} KB)")


if __name__ == "__main__":
    main()
