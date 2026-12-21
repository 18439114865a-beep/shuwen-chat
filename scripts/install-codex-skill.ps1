param(
    [string]$PythonExe = ''
)

$ErrorActionPreference = 'Stop'
$rootDir = Split-Path -Parent $PSScriptRoot
$templatePath = Join-Path $rootDir 'skills\shuwen-branch\SKILL.md.template'
$bridgePath = Join-Path $rootDir 'codex_bridge.py'

if (-not $PythonExe) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $cmd) { $cmd = Get-Command python3 -ErrorAction SilentlyContinue }
    if ($cmd) {
        $PythonExe = $cmd.Source
    } else {
        $codexLbPy = Join-Path $env:LOCALAPPDATA 'codex-lb\.venv\Scripts\python.exe'
        if (Test-Path $codexLbPy) {
            $PythonExe = $codexLbPy
        } else {
            throw '未找到 Python 3，请通过 -PythonExe 指定路径或将 python 加入 PATH。'
        }
    }
}

$codexHome = if ($env:CODEX_HOME) { $env:CODEX_HOME } else { Join-Path $env:USERPROFILE '.codex' }
$targetDir = Join-Path $codexHome 'skills\shuwen-branch'
New-Item -ItemType Directory -Force -Path $targetDir | Out-Null

$content = Get-Content -Path $templatePath -Raw -Encoding UTF8
$content = $content.Replace('{{PYTHON_CMD}}', $PythonExe).Replace('{{BRIDGE_PATH}}', $bridgePath)

$targetFile = Join-Path $targetDir 'SKILL.md'
Set-Content -Path $targetFile -Value $content -Encoding UTF8
Write-Output "已安装 Codex 全局 Skill 到: $targetFile"
Write-Output "在 Codex 对话中说出「用树问打开」或使用 `$shuwen-branch 即可触发。"
