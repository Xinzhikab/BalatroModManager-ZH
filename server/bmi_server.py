#!/usr/bin/env python3
"""本地 BMI 服务器 — 给 skyline69/balatro-mod-manager (BMM) 用的离线 mod 索引。

BMM v0.4.1 的官方后端 api-bmi.dasguney.com 已随项目归档停服，界面会报
"No catalog mods loaded / BMI health check failed"。本脚本读取本地
balatro-mod-index 仓库（含每个 mod 的 meta.json / description.md /
thumbnail.jpg），按 BMM 期望的 BMI HTTP 协议提供目录、详情、缩略图和下载地址。

用法:
    python bmi_server.py [--port 8787] [--index <index 仓库路径>]

然后以环境变量启动 BMM:
    set BMI_SERVER_URL=http://127.0.0.1:8787
    BMM.exe
"""

import argparse
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

DEFAULT_INDEX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index")
MODS_SUBDIR = "mods"

# 按需翻译：直接复用 translate_descriptions 的保护/修复逻辑。
# 用延迟导入，翻译模块有问题时服务器照样能起来（回退英文）。
try:
    from translate_descriptions import translate_markdown as _translate_markdown
except ImportError:  # 单独部署 server 目录时可能没有同目录模块
    _translate_markdown = None

# 按需翻译串行化，避免并发点开多个 mod 时把免费接口打到限流。
TRANSLATE_LOCK = threading.Lock()


def translate_on_demand(text):
    """实时翻译一段 markdown。失败时抛异常，由调用方回退原文。"""
    if _translate_markdown is None:
        raise RuntimeError("translate_descriptions 模块不可用")
    with TRANSLATE_LOCK:
        return _translate_markdown(text)


CATALOG = []          # list[dict]，按启动时扫描结果排序前
BY_ID = {}            # id -> dict
LOCK = threading.Lock()


def load_catalog(index_root):
    """扫描 index/mods/*/ 构造 BMM 能解析的 BmiMod 列表。"""
    mods_dir = os.path.join(index_root, MODS_SUBDIR)
    if not os.path.isdir(mods_dir):
        sys.exit(f"找不到索引目录: {mods_dir}")

    items = []
    for dir_name in sorted(os.listdir(mods_dir)):
        mod_path = os.path.join(mods_dir, dir_name)
        meta_path = os.path.join(mod_path, "meta.json")
        if not os.path.isfile(meta_path):
            continue
        try:
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, json.JSONDecodeError) as exc:
            print(f"跳过 {dir_name}: meta.json 读取失败 ({exc})")
            continue

        desc = ""
        desc_path = os.path.join(mod_path, "description.md")
        if os.path.isfile(desc_path):
            try:
                with open(desc_path, encoding="utf-8") as fh:
                    desc = fh.read()
            except OSError:
                pass

        # 机翻简介优先（translate_descriptions.py 产出）。没有就回退英文原文。
        zh_path = os.path.join(mod_path, "description.zh.md")
        if os.path.isfile(zh_path):
            try:
                with open(zh_path, encoding="utf-8") as fh:
                    zh = fh.read().strip()
                if zh:
                    desc = zh
            except OSError:
                pass

        has_thumb = os.path.isfile(os.path.join(mod_path, "thumbnail.jpg"))
        # 索引里约 1/4 的 meta.json 没有 last-updated；留 0 表示未知，
        # 按更新时间倒序时自然沉到最后，不会被误当成“刚更新”。
        updated = meta.get("last-updated") or 0

        items.append({
            "id": dir_name,
            "dir_name": dir_name,
            "name": meta.get("title") or dir_name.split("@")[-1],
            "author": meta.get("author") or "Unknown",
            "version": str(meta.get("version") or ""),
            "summary": (desc.split("\n", 1)[0].strip()[:200] if desc else ""),
            "categories": meta.get("categories") or ["Miscellaneous"],
            "repo": meta.get("repo") or "",
            "requires_steamodded": bool(meta.get("requires-steamodded")),
            "requires_talisman": bool(meta.get("requires-talisman")),
            "download_url": meta.get("downloadURL") or "",
            "folder_name": meta.get("folderName") or "",
            "description": desc,
            "thumbnail_url": f"/thumbnails/{dir_name}.webp" if has_thumb else "",
            "updated_at": str(int(updated)),
            "deleted": False,
        })

    return items


def sort_items(items, mode):
    key_name = lambda m: (m["name"] or "").lower()
    key_upd = lambda m: int(m.get("updated_at") or 0)
    table = {
        "name_desc": (key_name, True),
        "updated_asc": (key_upd, False),
        "updated_desc": (key_upd, True),
        "downloads_asc": (key_upd, False),
        "downloads_desc": (key_upd, True),
        "name_asc": (key_name, False),
    }
    key, rev = table.get(mode, table["name_asc"])
    return sorted(items, key=key, reverse=rev)


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalBMI/1.0"

    def log_message(self, fmt, *args):  # 安静一点，只打错误
        if args and str(args[0]).startswith(("4", "5")):
            print(f"{self.command} {self.path} -> {args[0]}")

    # ---- 基础输出 ----
    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    # ---- 路由 ----
    def do_GET(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path).strip("/")
        query = parse_qs(parsed.query)

        if path in ("healthz", "health"):
            return self._send(200, "ok", "text/plain")

        if path == "mods":
            return self._page(query)

        if path == "mods/changed":
            since = int((query.get("since") or ["0"])[0] or 0)
            with LOCK:
                changed = [m for m in CATALOG if int(m["updated_at"]) > since]
            changed = sort_items(changed, (query.get("sort") or ["name_asc"])[0])
            return self._json({"items": changed, "next_cursor": None})

        if path.startswith("mods/") and path.endswith("/download"):
            mod_id = path[len("mods/"):-len("/download")]
            return self._download(mod_id)

        if path.startswith("mods/"):
            mod_id = path[len("mods/"):]
            return self._detail(mod_id)

        if path.startswith("thumbnails/"):
            return self._thumbnail(path[len("thumbnails/"):])

        return self._json({"error": "not found", "path": path}, 404)

    def do_POST(self):
        parsed = urlparse(self.path)
        path = unquote(parsed.path).strip("/")
        # 读掉 body 避免 keep-alive 卡住
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        if path.startswith("mods/") and path.endswith("/download"):
            mod_id = path[len("mods/"):-len("/download")]
            item = BY_ID.get(mod_id)
            if not item or not item["download_url"]:
                return self._json({"error": "mod not found"}, 404)
            return self._json({"download_url": item["download_url"]})
        return self._json({"error": "not found"}, 404)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()

    # ---- 具体响应 ----
    def _page(self, query):
        try:
            limit = int((query.get("limit") or ["200"])[0])
        except ValueError:
            limit = 200
        limit = max(1, min(limit, 1000))
        try:
            offset = int((query.get("cursor") or ["0"])[0] or 0)
        except ValueError:
            offset = 0

        mode = (query.get("sort") or ["name_asc"])[0]
        with LOCK:
            ordered = sort_items(CATALOG, mode)
        chunk = ordered[offset:offset + limit]
        nxt = offset + limit
        return self._json({
            "items": chunk,
            "next_cursor": str(nxt) if nxt < len(ordered) else None,
        })

    def _download(self, mod_id):
        item = BY_ID.get(mod_id)
        if not item or not item["download_url"]:
            return self._json({"error": "mod not found"}, 404)
        return self._json({"download_url": item["download_url"]})

    def _detail(self, mod_id):
        """mod 详情。没有预翻译文时，这里实时翻一份并落盘缓存。"""
        item = BY_ID.get(mod_id)
        if not item:
            return self._json({"error": "mod not found"}, 404)

        mod_dir = os.path.join(self.server.index_root, MODS_SUBDIR, mod_id)
        zh_path = os.path.join(mod_dir, "description.zh.md")
        en_path = os.path.join(mod_dir, "description.md")

        if os.path.isfile(zh_path):
            try:
                with open(zh_path, encoding="utf-8") as fh:
                    zh = fh.read()
                if zh.strip():
                    return self._json({**item, "description": zh})
            except OSError:
                pass

        # 没预翻：点开时实时翻（失败就回英文原文，不影响使用）
        if os.path.isfile(en_path):
            try:
                with open(en_path, encoding="utf-8") as fh:
                    en = fh.read()
                if en.strip():
                    zh = translate_on_demand(en)
                    with open(zh_path, "w", encoding="utf-8", newline="") as fh:
                        fh.write(zh)
                    return self._json({**item, "description": zh})
            except Exception as exc:  # noqa: BLE001 - 翻译失败不该挡住详情
                print(f"按需翻译失败 {mod_id}: {exc}")

        return self._json(item)

    def _thumbnail(self, name):
        mod_id = name[:-5] if name.endswith(".webp") else name
        path = os.path.join(self.server.index_root, MODS_SUBDIR, mod_id, "thumbnail.jpg")
        if not os.path.isfile(path):
            return self._json({"error": "no thumbnail"}, 404)
        with open(path, "rb") as fh:
            data = fh.read()
        return self._send(200, data, "image/jpeg")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8787)
    ap.add_argument("--index", default=DEFAULT_INDEX)
    args = ap.parse_args()

    items = load_catalog(args.index)
    if not items:
        sys.exit("索引里没有可用 mod")

    global CATALOG
    CATALOG = items
    BY_ID.clear()
    BY_ID.update({m["id"]: m for m in items})

    httpd = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    httpd.index_root = args.index
    print(f"BMI 本地服务器已启动: http://127.0.0.1:{args.port}")
    print(f"索引: {args.index}  共 {len(items)} 个 mod")
    print("启动 BMM 时设置 BMI_SERVER_URL 指向此地址。Ctrl+C 结束。")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
