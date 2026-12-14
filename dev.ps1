[CmdletBinding()]
param(
    [ValidateRange(1024, 65535)]
    [int]$Port = 8765,
    [string]$AssettoCorsaPath = ''
)

$ErrorActionPreference = 'Stop'
$repoRoot = $PSScriptRoot
$localPython = Join-Path $repoRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $localPython)) {
    throw 'Create .venv with Python 3.12+ and install requirements.txt before running dev.ps1. See README.md.'
}

$env:PADDOCK_ROOT = Join-Path $repoRoot 'state\local'
$env:PADDOCK_DATA_DIR = Join-Path $env:PADDOCK_ROOT 'state'
$env:PADDOCK_PUBLIC_ORIGIN = ''
$env:PADDOCK_JOIN_HOST = ''
$env:PADDOCK_LOCAL_ASSETS = $AssettoCorsaPath
New-Item -ItemType Directory -Path $env:PADDOCK_ROOT -Force | Out-Null

$setupAccount = @'
import json
import os
import secrets
from pathlib import Path

from account_store import AccountStore

store = AccountStore()
credentials_path = Path(os.environ["PADDOCK_ROOT"]) / "login.json"
if not credentials_path.exists():
    username = "dev-owner"
    if any(user["username"] == username for user in store.list_users()):
        raise SystemExit("dev-owner already exists. Reset its password with manage.py if needed.")
    credentials = {"username": username, "password": secrets.token_urlsafe(12)}
    store.add_user(username, credentials["password"], "owner")
    credentials_path.write_text(json.dumps(credentials, indent=2) + "\n", encoding="utf-8")
credentials = json.loads(credentials_path.read_text(encoding="utf-8"))
print("Local username: " + credentials["username"])
print("Local password: " + credentials["password"])
'@

Push-Location $repoRoot
try {
    $setupAccount | & $localPython -
    if ($LASTEXITCODE -ne 0) {
        throw 'Could not prepare the local development account.'
    }
    Write-Host "Panel:   http://127.0.0.1:$Port/"
    Write-Host "Preview: http://127.0.0.1:$Port/preview"
    & $localPython -m uvicorn dev:create_app --factory --host 127.0.0.1 --port $Port --reload --no-proxy-headers
}
finally {
    Pop-Location
}
