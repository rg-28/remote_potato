# One-command start for Mode A on Windows. Extra args go to the server, e.g.:
#   .\scripts\start-server.ps1 --profile browser
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$Venv = Join-Path $Root 'server\.venv'
$Py = Join-Path $Venv 'Scripts\python.exe'
$Req = Join-Path $Root 'server\requirements.txt'

if (-not (Test-Path $Py)) {
    Write-Host 'Creating virtualenv in server\.venv ...'
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv $Venv }
    elseif (Get-Command python -ErrorAction SilentlyContinue) { python -m venv $Venv }
    else { throw 'Python 3 not found. Install it from https://www.python.org/downloads/ (tick "Add to PATH").' }
    if ($LASTEXITCODE -ne 0) { throw 'Creating the virtualenv failed.' }
}

$Stamp = Join-Path $Venv '.requirements.sha'
$Want = (Get-FileHash $Req -Algorithm SHA256).Hash
if (-not (Test-Path $Stamp) -or ((Get-Content $Stamp -Raw).Trim() -ne $Want)) {
    Write-Host 'Installing dependencies ...'
    & $Py -m pip install --disable-pip-version-check -q -r $Req
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed.' }
    Set-Content -Path $Stamp -Value $Want
}

Set-Location (Join-Path $Root 'server')
& $Py -m remote_server @args
exit $LASTEXITCODE
