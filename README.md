# Balatro Mod 管理器 · 中文版

![界面截图](docs/screenshot-main.jpg)

[skyline69/balatro-mod-manager](https://github.com/skyline69/balatro-mod-manager) v0.4.1 的汉化分支。
上游 2026-09-29 已归档停更、官方后端 `api-bmi.dasguney.com` 已停服，本分支做了三件事：

1. **界面汉化** + 像素中文字体
2. **接 Thunderstore 作为 mod 源**（替代已停服的官方后端）
3. **简介实时机翻**（打开哪个翻哪个，不预翻）

## 下载

[**⬇ 下载最新版**](https://github.com/Xinzhikab/BalatroModManager-ZH/releases/latest)（10.4 MB）

解压后双击 `启动.bat` 或 `BMM.exe`。

## 快速开始

```
dist/
├─ BMM.exe       免安装主程序
└─ 启动.bat
```

双击 `启动.bat` 或直接双击 `BMM.exe`。

配置与数据在 `%APPDATA%\Balatro\`（`bmm_storage.db`、`zh_translate_cache/` 等）。

## 功能

| 功能 | 说明 |
|---|---|
| Mod 浏览 | 242 个包，来自 Thunderstore Balatro 社区 |
| 界面语言 | 全中文（导航、分类、按钮、弹窗、设置） |
| 简介翻译 | 打开详情页时实时翻成中文，结果落盘缓存 |
| 本地 mod | 扫描 `%APPDATA%\Balatro\Mods`，支持启停/卸载 |
| 备份 | 存档与 mod 配置备份恢复 |

## 相对上游的改动

### 1. 界面汉化

上游前端**没有 i18n 框架**（源码里 0 处 `i18n`、无语言切换），所以直接把中文字面量写进模板，编译进 exe。

覆盖 190+ 处 / 37 个文件。工具见 `tools/`：

```bash
python tools/extract_strings.py <src> <out.json>   # 提取待译文案
python tools/apply_zh.py <src> docs/zh-CN.json     # 应用译文
python tools/find_missing.py                        # 复查残留
```

### 2. 像素中文字体

`M6X11` 是纯像素英文字体，无中日韩字形。改动：

- `@font-face` 加 `unicode-range`，把 M6X11 限定在拉丁区段
- 引入 [Fusion Pixel 12px](https://github.com/TakWolf/fusion-pixel-font)（OFL-1.1）作中文像素字体
- 批量在 126 处 `font-family` 插入 `"FusionPixel"`

```bash
python tools/patch_fonts.py <src>
```

### 3. 修复 Lovely 检测（关键）

Lovely 0.10.0 把 Windows 注入器从 `version.dll` **改名成 `winmm.dll`**，而 BMM v0.4.1 全部写死 `version.dll`，导致永远报「未检测到 Lovely」。

**不能**用假 `version.dll` 绕过——Lovely 启动时会扫描游戏目录，发现 `version.dll` 就判定「检测到旧版安装」并拒绝启动。

改动：新增 `INJECTOR_DLL_NAMES` / `resolve_injector_dll()` / `any_injector_exists()`，检测与下载兼容两种文件名。见 `tools/patch_lovely.py`。

### 4. 接入 Thunderstore

官方 BMI 后端停服后，改为：

- `server/build_ts_catalog.py` 从 `thunderstore.io/c/balatro/api/v1/package/` 拉 242 个包，生成 `catalog.json`
- Rust 端 `fetch_repo_mods` 读本地 catalog，不再请求网络
- 其余 6 个 BMI 调用点全部改为返回空值（详见 `commands/repo.rs`）

**为什么不用 `.data` 端点做列表**：那个端点是单包详情用的，列表走 v1 API 一次拿全量更高效。

### 5. 简介实时翻译

**不做全量预翻**。242 个包且持续更新，预翻永远追不上，免费接口还有限流。

改为：打开详情页时才翻那一个，结果按 hash 落盘缓存到 `%APPDATA%\Balatro\zh_translate_cache\`。

**完整 README 从哪来**：Thunderstore 的 API `description` 字段只有一行摘要，完整 README 在详情页的 React Router `.data` 端点：

```
https://thunderstore.io/c/balatro/p/{owner}/{name}/.data
```

返回扁平 JSON 数组，`"readme"` 后面跟 `"html"` 键。**只有 6~10 KB**，比下载整个包（可能 2.5 MB）快几十倍。

**术语保护**：翻译前把专有名词换成占位符，翻完还原。三类：

| 类型 | 例子 | 处理 |
|---|---|---|
| mod / 框架名 | Steamodded、Lovely、Balatro | 原样保留英文 |
| 平台 / 工具 | Windows、Steam Deck、Flatpak、.zip | 原样保留 |
| 卡牌术语 | Joker→小丑牌、Chips→筹码、Mult→倍率 | 换成官方中文 |

术语依据 [BalatroLab 中文数据库](https://balatrolab.com/zh/database)。

**HTML 翻译**：README 是 HTML，直接喂给翻译接口会打乱标签。所以按 `<...>` 切分，只翻标签之间的文本，标签原样拼回。

## 从源码构建

前提：Rust (rustup) + MSVC Build Tools + Bun + WebView2

```bash
cd src/bmm-fork
bun install --allow-scripts
bun run tauri build --no-bundle      # 只出 exe
bun run tauri build --bundles nsis   # 出安装包
```

产物在 `src/bmm-fork/target/release/`。

**注意**：`cargo build` 直编会走 dev 模式（回退 devUrl），必须用 `tauri build` 才会嵌入前端资源。

## 重新生成 mod 目录

`server/index/` 和 `catalog.json` 不入库（133 MB 上游数据），需要时重新生成：

```bash
# 1. 拉 Thunderstore 数据
curl -o server/ts_balatro.json https://thunderstore.io/c/balatro/api/v1/package/

# 2. 转成 BMM 的 catalog 格式
python server/build_ts_catalog.py
```

产物 `server/catalog.json` 复制到 `dist/` 或 exe 同目录即可。

## 许可证

上游 GPL-3.0，本分支同样遵循。
Fusion Pixel 字体为 OFL-1.1，许可证见 `src/bmm-fork/static/fonts/fusion-pixel-OFL.txt`。

## 已知限制

- 翻译依赖 Google 免费接口，**需要能访问 Google**；不可用时显示英文原文
- 免费接口有限流，偶尔会看到英文未翻
- mod 标题保持英文（`title` 是安装状态、启用状态、文件夹名的逻辑键，翻译会全线错乱）
- 无版本更新检查（Thunderstore 的 `automatic-version-check` 未实现）
- 无缩略图缓存（直接加载 Thunderstore CDN）
