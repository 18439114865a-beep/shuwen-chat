param(
    [string]$PythonExe = ''
)

$ErrorActionPreference = 'Stop'
$rootDir = Split-Path -Parent $PSScriptRoot
$mcpScript = Join-Path $rootDir 'mcp_server.py'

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
New-Item -ItemType Directory -Force -Path $codexHome | Out-Null
$configPath = Join-Path $codexHome 'config.toml'
if (-not (Test-Path $configPath)) { Set-Content -Path $configPath -Value '' -Encoding UTF8 }

$raw = Get-Content -Path $configPath -Raw -Encoding UTF8
if ($raw -match '(?m)^\[mcp_servers\.shuwen\]\s*$') {
    Write-Output "config.toml 中已存在 [mcp_servers.shuwen]，无需重复添加: $configPath"
    exit 0
}

$block = @"

[mcp_servers.shuwen]
command = '$PythonExe'
args = ['$mcpScript']
startup_timeout_sec = 30
"@

Add-Content -Path $configPath -Value $block -Encoding UTF8
Write-Output "已将 [mcp_servers.shuwen] 注册到: $configPath"
Write-Output "重启 Codex Desktop / CLI 后即可原生调用 open_tree_in_shuwen 等 MCP 工具。"
