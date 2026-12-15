<#
Create a Windows desktop shortcut (.lnk) pointing at the tool's
launcher .bat with a custom icon. Called by install.bat as the last
step so the teammate sees a branded icon on their desktop instead of
having to navigate to the install folder each time.

Idempotent — re-running just rewrites the shortcut to the latest
target/icon paths, which is what we want when the tool moves.
#>
param(
    [Parameter(Mandatory=$true)][string]$BatPath,
    [Parameter(Mandatory=$true)][string]$IconPath,
    [Parameter(Mandatory=$true)][string]$ShortcutName
)

$desktop = [Environment]::GetFolderPath('Desktop')
$lnkPath = Join-Path $desktop "$ShortcutName.lnk"

$ws  = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut($lnkPath)
$lnk.TargetPath       = $BatPath
$lnk.WorkingDirectory = Split-Path $BatPath -Parent
$lnk.IconLocation     = $IconPath
$lnk.Description      = $ShortcutName
$lnk.Save()

Write-Output "Created desktop shortcut: $lnkPath"
