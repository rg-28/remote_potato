# Allows inbound TCP on the Remote Potato port for *Private* networks only.
# Run once:  powershell -ExecutionPolicy Bypass -File scripts\windows-firewall.ps1 [-Port 8765] [-Remove]
param([int]$Port = 8765, [switch]$Remove)
$Name = "Remote Potato (TCP $Port)"
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    $argList = "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Port $Port"
    if ($Remove) { $argList += ' -Remove' }
    Start-Process powershell -Verb RunAs -ArgumentList $argList
    exit
}
Get-NetFirewallRule -DisplayName $Name -ErrorAction SilentlyContinue | Remove-NetFirewallRule
if (-not $Remove) {
    New-NetFirewallRule -DisplayName $Name -Direction Inbound -Protocol TCP -LocalPort $Port `
        -Action Allow -Profile Private | Out-Null
    Write-Host "Added firewall rule '$Name' (Private networks). Make sure your Wi-Fi is set to Private."
} else {
    Write-Host "Removed firewall rule '$Name'."
}
Start-Sleep -Seconds 3
