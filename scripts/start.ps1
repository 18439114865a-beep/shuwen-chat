param(
    [switch]$NoOpen,
    [int]$Port = 2456,
    [string]$Upstream = 'http://127.0.0.1:2455'
)

$ErrorActionPreference = 'Stop'
$rootDir = Split-Path -Parent $PSScriptRoot
$url = "http://127.0.0.1:$Port"
$healthUrl = "$url/health"
$pidFile = Join-Path $rootDir 'server.pid'
$logOut = Join-Path $rootDir 'server.log'
$logErr = Join-Path $rootDir 'server-error.log'

function Test-HttpOk([string]$TargetUrl) {
    try {
        $resp = Invoke-WebRequest -Uri $TargetUrl -UseBasicParsing -TimeoutSec 2
        return ($resp.StatusCode -ge 200 -and $resp.StatusCode -lt 300)
    } catch {
        return $false
    }
}

if (-not (Test-HttpOk $healthUrl)) {
    $pythonCmd = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pythonCmd) {
        $pythonCmd = Get-Command python3 -ErrorAction SilentlyContinue
    }
    if (-not $pythonCmd) {
        $codexLbPy = Join-Path $env:LOCALAPPDATA 'codex-lb\.venv\Scripts\python.exe'
        if (Test-Path $codexLbPy) {
            $pythonExe = $codexLbPy
        } else {
            throw '未找到 Python 3，请先安装 Python 3.10+ 并加入 PATH。'
        }
    } else {
        $pythonExe = $pythonCmd.Source
    }

    $serverScript = Join-Path $rootDir 'server.py'
    $proc = Start-Process -FilePath $pythonExe `
        -ArgumentList @($serverScript, '--host', '127.0.0.1', '--port', "$Port", '--upstream', $Upstream) `
        -WorkingDirectory $rootDir `
        -WindowStyle Hidden `
        -PassThru `
        -RedirectStandardOutput $logOut `
        -RedirectStandardError $logErr

    Set-Content -Path $pidFile -Value $proc.Id -Encoding ASCII

    $ready = $false
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Milliseconds 200
        if (Test-HttpOk $healthUrl) {
            $ready = $true
            break
        }
    }

    if (-not $ready) {
        throw "树问本地服务启动超时，请查看日志: $logErr"
    }
}

if (-not $NoOpen) {
    Start-Process $url
}
