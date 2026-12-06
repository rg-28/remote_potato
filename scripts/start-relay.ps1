# Runs the Mode B relay locally on Windows.
#   .\scripts\start-relay.ps1 [--port 8080] [--public-url https://remote.example.com]
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root 'relay\.venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
$Req = Join-Path $Root 'relay\requirements.txt'
if (-not (Test-Path $Py)) {
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv $Venv } else { python -m venv $Venv }
    if ($LASTEXITCODE -ne 0) { throw 'Creating the virtualenv failed.' }
}
$Stamp = Join-Path $Venv '.requirements.sha'
$Want = (Get-FileHash $Req -Algorithm SHA256).Hash
if (-not (Test-Path $Stamp) -or ((Get-Content $Stamp -Raw).Trim() -ne $Want)) {
    & $Py -m pip install --disable-pip-version-check -q -r $Req
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }
    Set-Content -Path $Stamp -Value $Want
}
& $Py (Join-Path $Root 'relay\relay.py') @args
exit $LASTEXITCODE
