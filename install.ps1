param(
    [switch]$CurrentSessionOnly
)
$ErrorActionPreference = "Stop"
$HomePath = (Resolve-Path $PSScriptRoot).Path
$Compiler = Join-Path $HomePath "silkcc.cmd"
$Python = Get-Command python -ErrorAction SilentlyContinue
if (-not $Python) {
    $Python = Get-Command py -ErrorAction SilentlyContinue
}
if (-not $Python) {
    throw "Python 3 が見つかりません。Python 3 をインストールしてから再実行してください。"
}
if (-not (Test-Path $Compiler)) { throw "silkcc.cmd が見つかりません: $Compiler" }

$CurrentPath = [Environment]::GetEnvironmentVariable("Path", "User")
$PathItems = @()
if ($CurrentPath) { $PathItems = $CurrentPath -split ";" | Where-Object { $_ } }
if ($PathItems -notcontains $HomePath) { $PathItems += $HomePath }

if ($CurrentSessionOnly) {
    $env:SILK_C_COMP_HOME = $HomePath
    $env:PATH = "$HomePath;$env:PATH"
} else {
    [Environment]::SetEnvironmentVariable("SILK_C_COMP_HOME", $HomePath, "User")
    [Environment]::SetEnvironmentVariable("Path", ($PathItems -join ";"), "User")
    $env:SILK_C_COMP_HOME = $HomePath
    $env:PATH = "$HomePath;$env:PATH"
}
Write-Host "silk-c-comp を登録しました。"
Write-Host "SILK_C_COMP_HOME=$HomePath"
Write-Host "新しいターミナルで silkcc --version / silkcc source.c を実行できます。"
