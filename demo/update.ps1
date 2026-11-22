# Pulls the latest demo and rebuilds its container. Windows PowerShell:
#
#   .\demo\update.ps1
#
# It starts the Cloudflare Tunnel too once demo/.env holds a TUNNEL_TOKEN, and
# only the demo on this machine otherwise. It never touches the real tool.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

git fetch --prune origin
if ($LASTEXITCODE) { throw 'Could not reach GitHub to fetch updates.' }

# When the branch this copy follows has been merged and deleted, follow main instead.
git rev-parse --verify --quiet '@{upstream}' *> $null
if ($LASTEXITCODE) {
    git switch main
    if ($LASTEXITCODE) { throw 'The branch this copy followed is gone, and switching to main failed.' }
}

git pull --ff-only
if ($LASTEXITCODE) { throw 'Could not fast-forward. Check "git status" in this folder for local changes.' }

$profiles = @()
if ((Test-Path .env) -and (Select-String -Path .env -Pattern '^\s*TUNNEL_TOKEN=\S' -Quiet)) {
    $profiles = @('--profile', 'tunnel')
} else {
    Write-Host 'No TUNNEL_TOKEN in demo/.env, so only the local demo is started.'
}

docker compose @profiles up -d --build
if ($LASTEXITCODE) { throw 'docker compose failed.' }
docker compose @profiles ps
