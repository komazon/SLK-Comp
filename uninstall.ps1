$ErrorActionPreference = "Stop"
$HomePath = (Resolve-Path $PSScriptRoot).Path
$CurrentPath = [Environment]::GetEnvironmentVariable("Path", "User")
if ($CurrentPath) {
    $Items = $CurrentPath -split ";" | Where-Object { $_ -and $_ -ne $HomePath }
    [Environment]::SetEnvironmentVariable("Path", ($Items -join ";"), "User")
}
$SavedHome = [Environment]::GetEnvironmentVariable("SILK_C_COMP_HOME", "User")
if ($SavedHome -eq $HomePath) {
    [Environment]::SetEnvironmentVariable("SILK_C_COMP_HOME", $null, "User")
}
Write-Host "ユーザー環境変数から silk-c-comp を解除しました。"
