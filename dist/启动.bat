@echo off
rem Balatro Mod 管理器（中文便携版）启动脚本
rem 便携版：无需安装，exe 在哪就从哪跑。配置与数据仍在 %APPDATA%\Balatro 下。
setlocal
set "HERE=%~dp0"
set "BMM=%HERE%BMM.exe"

if not exist "%BMM%" (
    echo [错误] 找不到 BMM.exe
    echo         请把本脚本放在 BMM.exe 同目录。
    pause
    exit /b 1
)

start "" "%BMM%"
endlocal
