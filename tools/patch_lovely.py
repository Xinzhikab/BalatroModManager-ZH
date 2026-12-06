"""修补 BMM 的 Lovely 检测：Lovely 0.10.0 起 Windows 二进制从 version.dll 改名为 winmm.dll。

BMM v0.4.1 全部写死 version.dll，导致：
  - 界面报 "Lovely Not Detected"
  - 下载官方 zip 后报 "version.dll not found in downloaded zip"
  - 无法开关 modded 模式

本脚本做最小侵入改造：
  1. bmm-lib/src/lovely.rs 增加 INJECTOR_DLL_NAMES 与 resolve_injector_dll()
  2. 所有 game_path.join("version.dll") 改为走解析函数
  3. 下载解压时同时接受 winmm.dll（优先）
  4. commands/lovely.rs、commands/init.rs 的检测同样兼容两种名字

用法: python patch_lovely.py <bmm-fork 根目录>
"""
import os
import re
import sys

HELPER = '''
/// Lovely 的 Windows 注入器文件名。
///
/// Lovely 0.10.0 起把 Windows 二进制从 `version.dll` 改名为 `winmm.dll`
/// （上游公告：升级时必须删掉旧的 version.dll）。
/// 为了同时兼容新旧版本，这里按优先级列出两个候选名。
pub const INJECTOR_DLL_NAMES: [&str; 2] = ["winmm.dll", "version.dll"];

/// 在游戏目录里找出实际存在的注入器文件；都不存在时返回首选名（winmm.dll），
/// 作为「应该安装到哪里」的目标路径。
pub fn resolve_injector_dll(game_path: &Path) -> PathBuf {
    for name in INJECTOR_DLL_NAMES {
        let candidate = game_path.join(name);
        if candidate.exists() {
            return candidate;
        }
        let mut disabled = std::ffi::OsString::from(name);
        disabled.push(".disabled");
        let disabled_path = game_path.join(disabled);
        if disabled_path.exists() {
            return candidate;
        }
    }
    game_path.join(INJECTOR_DLL_NAMES[0])
}

/// 游戏目录里是否已存在任一 Lovely 注入器（含 `.disabled` 变体）。
pub fn any_injector_exists(game_path: &Path) -> bool {
    INJECTOR_DLL_NAMES.iter().any(|name| {
        injector_artifact_exists(&game_path.join(name))
    })
}
'''


def patch_lib_lovely(path):
    src = open(path, encoding="utf-8").read()
    orig = src

    # 1) 插入 helper（放在 injector_artifact_exists 之前）
    anchor = "/// Returns true if an active injector file or its legacy `.disabled` variant exists."
    if anchor in src and "INJECTOR_DLL_NAMES" not in src:
        src = src.replace(anchor, HELPER.strip() + "\n\n" + anchor, 1)

    # 2) 文档注释更新
    src = src.replace(
        "//! - **Windows/Linux (Proton)**: Uses `version.dll` for DLL injection",
        "//! - **Windows/Linux (Proton)**: Uses `winmm.dll` (Lovely >= 0.10.0) or the legacy\n//!   `version.dll` for DLL injection",
    )

    # 3) ensure_version_dll_exists：目标路径走解析
    src = src.replace(
        "pub async fn ensure_version_dll_exists(game_path: &Path) -> Result<PathBuf, AppError> {\n    let dll_path = game_path.join(\"version.dll\");",
        "pub async fn ensure_version_dll_exists(game_path: &Path) -> Result<PathBuf, AppError> {\n    let dll_path = resolve_injector_dll(game_path);",
    )

    # 4) set_injector_enabled / is_injector_enabled 里的固定路径
    src = src.replace(
        'let active_path = game_path.join("version.dll");\n        let disabled_path = game_path.join("version.dll.disabled");',
        'let active_path = resolve_injector_dll(game_path);\n        let disabled_path = disabled_injector_path(&active_path).unwrap_or_else(|| game_path.join("winmm.dll.disabled"));',
    )

    # 5) 下载解压：优先 winmm.dll，回退 version.dll
    src = src.replace(
        '''    // Find and extract version.dll from the ZIP
    let mut found_dll = false;''',
        '''    // Find and extract the injector DLL from the ZIP.
    // Lovely >= 0.10.0 ships `winmm.dll`; older releases shipped `version.dll`.
    let mut found_dll = false;
    let mut chosen_entry: Option<usize> = None;''',
    )

    src = src.replace(
        '''        if entry_name.ends_with("version.dll") {
            log::info!("Found version.dll in zip archive");''',
        '''        let is_winmm = entry_name.ends_with("winmm.dll");
        let is_version = entry_name.ends_with("version.dll");
        // 优先 winmm.dll：先记下 version.dll，等扫完确认没有 winmm.dll 再用
        if is_version && chosen_entry.is_none() {
            chosen_entry = Some(i);
        }
        if is_winmm {
            log::info!("Found winmm.dll in zip archive");''',
    )

    src = src.replace(
        '''            found_dll = true;
            break;
        }
    }

    if !found_dll {
        return Err(AppError::InvalidState(
            "version.dll not found in downloaded zip".to_string(),
        ));
    }''',
        '''            found_dll = true;
            break;
        }
    }

    // 回退：只有旧版 version.dll 时也能装
    if !found_dll {
        if let Some(idx) = chosen_entry {
            log::info!("Found legacy version.dll in zip archive");
            let mut file = archive.by_index(idx).map_err(|e| AppError::FileRead {
                path: temp_zip.clone(),
                source: e.to_string(),
            })?;
            let mut outfile = File::create(target_path).map_err(|e| AppError::FileWrite {
                path: target_path.to_path_buf(),
                source: e.to_string(),
            })?;
            std::io::copy(&mut file, &mut outfile).map_err(|e| AppError::FileWrite {
                path: target_path.to_path_buf(),
                source: e.to_string(),
            })?;
            found_dll = true;
        }
    }

    if !found_dll {
        return Err(AppError::InvalidState(
            "winmm.dll / version.dll not found in downloaded zip".to_string(),
        ));
    }''',
    )

    if src != orig:
        open(path, "w", encoding="utf-8", newline="").write(src)
        return True
    return False


def patch_commands_lovely(path):
    src = open(path, encoding="utf-8").read()
    orig = src

    src = src.replace(
        "/// - Windows/Linux (Proton/Wine): checks for a `version.dll` artifact in the Balatro game directory",
        "/// - Windows/Linux (Proton/Wine): checks for a `winmm.dll` (Lovely >= 0.10.0) or\n///   legacy `version.dll` artifact in the Balatro game directory",
    )

    # Windows 分支
    src = src.replace(
        '''        if let Some(path) = db.get_installation_path().map_err(|e| e.to_string())? {
            let dll = PathBuf::from(path).join("version.dll");
            return Ok(lovely::injector_artifact_exists(&dll));
        }

        // Fallback to first detected Balatro path
        let candidates = bmm_lib::finder::get_balatro_paths_cached();
        if let Some(p) = candidates.first() {
            let dll = p.join("version.dll");
            return Ok(lovely::injector_artifact_exists(&dll));
        }
        return Ok(false);''',
        '''        if let Some(path) = db.get_installation_path().map_err(|e| e.to_string())? {
            return Ok(lovely::any_injector_exists(std::path::Path::new(&path)));
        }

        // Fallback to first detected Balatro path
        let candidates = bmm_lib::finder::get_balatro_paths_cached();
        if let Some(p) = candidates.first() {
            return Ok(lovely::any_injector_exists(p));
        }
        return Ok(false);''',
    )

    # Linux 分支
    src = src.replace(
        '''            // Check for both native (liblovely.so) and Proton (version.dll)
            let so = path.join("liblovely.so");
            let dll = path.join("version.dll");
            return Ok(
                lovely::injector_artifact_exists(&so) || lovely::injector_artifact_exists(&dll)
            );''',
        '''            // Check for both native (liblovely.so) and Proton (winmm.dll / version.dll)
            let so = path.join("liblovely.so");
            return Ok(
                lovely::injector_artifact_exists(&so) || lovely::any_injector_exists(&path)
            );''',
    )
    src = src.replace(
        '''        if let Some(p) = candidates.first() {
            let so = p.join("liblovely.so");
            let dll = p.join("version.dll");
            return Ok(
                lovely::injector_artifact_exists(&so) || lovely::injector_artifact_exists(&dll)
            );
        }''',
        '''        if let Some(p) = candidates.first() {
            let so = p.join("liblovely.so");
            return Ok(
                lovely::injector_artifact_exists(&so) || lovely::any_injector_exists(p)
            );
        }''',
    )

    if src != orig:
        open(path, "w", encoding="utf-8", newline="").write(src)
        return True
    return False


def patch_init(path):
    src = open(path, encoding="utf-8").read()
    orig = src
    # 检测类调用统一走 any_injector_exists
    src = re.sub(
        r'PathBuf::from\(([^)]*)\)\.join\("version\.dll"\)',
        r'bmm_lib::lovely::resolve_injector_dll(std::path::Path::new(&\1))',
        src,
    )
    src = re.sub(
        r'(\w+)\.join\("version\.dll"\)',
        r'bmm_lib::lovely::resolve_injector_dll(&\1)',
        src,
    )
    if src != orig:
        open(path, "w", encoding="utf-8", newline="").write(src)
        return True
    return False


def main():
    root = sys.argv[1]
    targets = [
        (os.path.join(root, "src-tauri", "bmm-lib", "src", "lovely.rs"), patch_lib_lovely),
        (os.path.join(root, "src-tauri", "src", "commands", "lovely.rs"), patch_commands_lovely),
        (os.path.join(root, "src-tauri", "src", "commands", "init.rs"), patch_init),
    ]
    for path, fn in targets:
        if not os.path.isfile(path):
            print(f"  MISSING {path}")
            continue
        changed = fn(path)
        print(f"  {'patched' if changed else 'unchanged'}  {os.path.relpath(path, root)}")


if __name__ == "__main__":
    main()
