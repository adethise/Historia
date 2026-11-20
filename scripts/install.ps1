# Historia developer/operator install.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\install.ps1
# Installs the pinned Python environment. The Discord capture sidecar step is added
# once the capture stack is chosen (ADR 0003).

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

Write-Host 'Python environment ready. Run tests with:  uv run pytest' -ForegroundColor Green
