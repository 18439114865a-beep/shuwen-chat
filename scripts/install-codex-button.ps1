param(
    [Parameter(Mandatory = $true)]
    [string[]]$ProjectPath
)

$ErrorActionPreference = 'Stop'
$startScript = Join-Path $PSScriptRoot 'start.ps1'

foreach ($proj in $ProjectPath) {
    if (-not (Test-Path $proj)) {
        Write-Warning "跳过不存在的目录: $proj"
        continue
    }
    $envDir = Join-Path $proj '.codex\environments'
    New-Item -ItemType Directory -Path $envDir -Force | Out-Null
    $tomlPath = Join-Path $envDir 'environment.toml'
    $projName = Split-Path -Leaf $proj
    $actionBlock = @"

[[actions]]
name = "启动树问"
icon = "run"
command = 'powershell -NoProfile -ExecutionPolicy Bypass -File "$startScript"'
"@
    if (Test-Path $tomlPath) {
        $existing = Get-Content -Path $tomlPath -Raw -Encoding UTF8
        if ($existing -notmatch 'name\s*=\s*"启动树问"') {
            [System.IO.File]::WriteAllText($tomlPath, $existing.TrimEnd() + "`n" + $actionBlock.TrimStart() + "`n", [System.Text.UTF8Encoding]::new($false))
            Write-Host "已追加按钮: $tomlPath"
        } else {
            Write-Host "已存在按钮: $tomlPath"
        }
    } else {
        $content = @"
version = 1
name = "$projName"

[setup]
script = ""
$actionBlock
"@
        [System.IO.File]::WriteAllText($tomlPath, $content.TrimEnd() + "`n", [System.Text.UTF8Encoding]::new($false))
        Write-Host "已创建按钮: $tomlPath"
    }
}
