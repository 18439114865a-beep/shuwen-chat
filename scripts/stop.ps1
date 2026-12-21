$ErrorActionPreference = 'SilentlyContinue'
$rootDir = Split-Path -Parent $PSScriptRoot
$pidFile = Join-Path $rootDir 'server.pid'
if (Test-Path $pidFile) {
    $pidVal = (Get-Content $pidFile -Raw).Trim()
    if ($pidVal -match '^\d+$') {
        Stop-Process -Id ([int]$pidVal) -Force -ErrorAction SilentlyContinue
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
}
Write-Output '树问本地服务已停止。'
