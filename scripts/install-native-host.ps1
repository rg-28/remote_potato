# Lets the browser extension start the relay whenever the browser opens (native messaging).
# Run once:  powershell -ExecutionPolicy Bypass -File scripts\install-native-host.ps1 [-Port 8080]
#            [-PublicUrl https://mypc.local:8080] [-ChromeExtensionId ID] [-Uninstall]
# TLS: if relay\certs\cert.pem + key.pem exist they are used (create them with OpenSSL, e.g. the one
# bundled with Git for Windows; see scripts/make-lan-cert.sh). Firefox needs TLS (wss://);
# Chrome/Edge also work with plain ws://localhost.
param([int]$Port = 8080, [string]$PublicUrl = '', [string]$ChromeExtensionId = '', [switch]$Uninstall)
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Name = 'com.remotepotato.relay'
$HostDir = Join-Path $Root 'relay\native-host'
$Manifest = Join-Path $HostDir "$Name.json"
$Wrapper = Join-Path $HostDir 'remote-potato-relay-host.bat'
$RegKeys = @{
    'HKCU:\Software\Mozilla\NativeMessagingHosts'        = 'firefox'
    'HKCU:\Software\Google\Chrome\NativeMessagingHosts'  = 'chrome'
    'HKCU:\Software\Microsoft\Edge\NativeMessagingHosts' = 'chrome'
}

if ($Uninstall) {
    foreach ($k in $RegKeys.Keys) { Remove-Item -Path "$k\$Name" -ErrorAction SilentlyContinue }
    Remove-Item -Recurse -Force $HostDir -ErrorAction SilentlyContinue
    Write-Host 'Removed the native messaging host.'
    exit 0
}

# Same virtualenv as scripts\start-relay.ps1.
$Venv = Join-Path $Root 'relay\.venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
if (-not (Test-Path $Py)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv $Venv } else { python -m venv $Venv }
    if ($LASTEXITCODE -ne 0) { throw 'Creating the virtualenv failed.' }
}
& $Py -m pip install --disable-pip-version-check -q -r (Join-Path $Root 'relay\requirements.txt')
if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }

$Cert = Join-Path $Root 'relay\certs\cert.pem'
$Key = Join-Path $Root 'relay\certs\key.pem'
$Scheme = 'http'
$TlsArgs = ''
if ((Test-Path $Cert) -and (Test-Path $Key)) { $Scheme = 'https'; $TlsArgs = "--cert `"$Cert`" --key `"$Key`"" }
if (-not $PublicUrl) { $PublicUrl = "${Scheme}://$($env:COMPUTERNAME.ToLower()).local:$Port" }

New-Item -ItemType Directory -Force -Path $HostDir | Out-Null
Set-Content -Path $Wrapper -Encoding ASCII -Value @"
@echo off
"$Py" "$Root\relay\native_host.py" --port $Port $TlsArgs --public-url "$PublicUrl" %*
"@

$origins = @()
if ($ChromeExtensionId) { $origins = @("chrome-extension://$ChromeExtensionId/") }
$manifestObj = [ordered]@{
    name = $Name; description = 'Remote Potato relay'; path = $Wrapper; type = 'stdio'
    allowed_extensions = @('remote-potato@example.org'); allowed_origins = $origins
}
# Firefox ignores allowed_origins and Chrome ignores allowed_extensions, so one file serves both.
$manifestObj | ConvertTo-Json | Set-Content -Path $Manifest -Encoding UTF8

foreach ($k in $RegKeys.Keys) {
    if ($RegKeys[$k] -eq 'chrome' -and -not $ChromeExtensionId) { continue }
    New-Item -Path "$k\$Name" -Force | Out-Null
    Set-ItemProperty -Path "$k\$Name" -Name '(default)' -Value $Manifest
    Write-Host "  registered: $k\$Name"
}
if (-not $ChromeExtensionId) { Write-Host '  (for Chrome/Edge re-run with -ChromeExtensionId <id from chrome://extensions>)' }
Write-Host ''
Write-Host "Relay for the extension: $($Scheme -replace 'http','ws')://localhost:$Port   phone: $PublicUrl"
Write-Host "Restart the browser. Allow TCP $Port in the firewall (scripts\windows-firewall.ps1 -Port $Port)."
