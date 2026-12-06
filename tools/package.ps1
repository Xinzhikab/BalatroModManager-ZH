# 打包脚本：把工作区压成可分发/归档的 zip
#
# 排除编译产物（target 3 GB、node_modules 167 MB），只保留：
#   - dist/         交付物（安装包 + 免安装 exe + 启动脚本）
#   - server/       索引服务器 + 翻译脚本 + 索引数据
#   - src/          汉化源码（不含 target/node_modules/build/.svelte-kit）
#   - tools/ docs/  汉化过程脚本与文档
#
# 用法:
#   pwsh -File tools/package.ps1
#   pwsh -File tools/package.ps1 -IncludeBuild   # 连构建产物一起（体积大）

param(
    [switch]$IncludeBuild,
    [string]$OutFile
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$name = 'BalatroModManager-ZH'
if (-not $OutFile) {
    $stamp = Get-Date -Format 'yyyyMMdd'
    $OutFile = Join-Path (Split-Path -Parent $root) "$name-$stamp.zip"
}

$stage = Join-Path $env:TEMP "bmmzh-stage-$(Get-Random)"
New-Item -ItemType Directory -Path $stage -Force | Out-Null
$dest = Join-Path $stage $name
New-Item -ItemType Directory -Path $dest -Force | Out-Null

Write-Host "打包源: $root"
Write-Host "暂存区: $dest"

# 用 robocopy 复制，带排除规则
$xd = @('target', 'node_modules', '.svelte-kit', '.git', '__pycache__')
if (-not $IncludeBuild) { $xd += 'build' }
$xdArgs = @()
foreach ($d in $xd) { $xdArgs += @('/XD', $d) }

foreach ($sub in @('dist', 'server', 'src', 'tools', 'docs')) {
    $s = Join-Path $root $sub
    if (-not (Test-Path $s)) { continue }
    $d = Join-Path $dest $sub
    robocopy $s $d /E /NFL /NDL /NJH /NJS /NP /MT:16 @xdArgs | Out-Null
    Write-Host "  已复制 $sub"
}

foreach ($f in @('README.md')) {
    $s = Join-Path $root $f
    if (Test-Path $s) { Copy-Item $s $dest -Force; Write-Host "  已复制 $f" }
}

# 统计
$files = Get-ChildItem $dest -Recurse -File
$sizeMB = [math]::Round((($files | Measure-Object Length -Sum).Sum / 1MB), 1)
Write-Host "`n暂存内容: $($files.Count) 个文件, $sizeMB MB"

if (Test-Path $OutFile) { Remove-Item $OutFile -Force }
Write-Host "压缩中..."
Compress-Archive -Path $dest -DestinationPath $OutFile -CompressionLevel Optimal
Remove-Item $stage -Recurse -Force

$zipMB = [math]::Round((Get-Item $OutFile).Length / 1MB, 1)
Write-Host "`n完成: $OutFile  ($zipMB MB)"
