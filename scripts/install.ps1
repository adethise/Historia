# Historia developer/operator install.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# Installs the pinned Python environment and the Node capture sidecar (ADR 0003).

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host 'uv not found. Install it with:  winget install --id astral-sh.uv -e' -ForegroundColor Yellow
    exit 1
}

uv python install 3.12
uv sync
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Write-Host 'Node.js not found. Install the LTS with:  winget install OpenJS.NodeJS.LTS' -ForegroundColor Yellow
    exit 1
}
npm ci --prefix sidecar
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host 'Ready. Tests:  uv run pytest   and   npm test --prefix sidecar' -ForegroundColor Green
