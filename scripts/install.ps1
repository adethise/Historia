# Historia install for Windows.
#
#   powershell -ExecutionPolicy Bypass -File scripts\install.ps1 [-Shortcut] [-Model large-v3] [-Check]
#
#   -Shortcut   add a "Historia" shortcut to the desktop (opens the window, no console)
#   -Model      download a Whisper model now so the first transcription does not wait
#               (auto, large-v3 ~3 GB, medium ~1.5 GB, small ~0.5 GB, tiny ~75 MB)
#   -Check      run the automated test suite afterwards
#
# Needs: uv (winget install --id astral-sh.uv -e) and Node.js LTS >= 22
# (winget install OpenJS.NodeJS.LTS). Installs a private Python 3.12, the Python
# dependencies, and the Discord capture sidecar. Nothing is recorded or uploaded.

param(
    [switch]$Shortcut,
    [string]$Model = '',
    [switch]$Check
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Fail($message) {
    Write-Host $message -ForegroundColor Yellow
    exit 1
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Fail 'uv not found. Install it with:  winget install --id astral-sh.uv -e   (then open a new terminal)'
}
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    Fail 'Node.js not found. Install the LTS with:  winget install OpenJS.NodeJS.LTS   (then open a new terminal)'
}
$nodeMajor = [int]((node --version).TrimStart('v').Split('.')[0])
if ($nodeMajor -lt 22) { Fail "Node.js $((node --version)) is too old; version 22 or newer is required." }

Write-Host '1/3 Python 3.12 and dependencies...' -ForegroundColor Cyan
uv python find 3.12 *> $null
if ($LASTEXITCODE -ne 0) { uv python install 3.12 }
# With an NVIDIA GPU, also install NVIDIA's cuBLAS/cuDNN (~1.2 GB): the driver alone
# is not enough for GPU transcription, and Historia refuses to fall back to the CPU.
$hasNvidia = [bool](Get-Command nvidia-smi -ErrorAction SilentlyContinue)
if ($hasNvidia) { uv sync --extra cuda } else { uv sync }
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '2/3 Discord capture sidecar...' -ForegroundColor Cyan
npm ci --prefix sidecar --no-audit --no-fund
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Write-Host '3/3 Checking speech-to-text hardware...' -ForegroundColor Cyan
uv run python -c "from historia.transcription.whisper import FasterWhisperStt as S; s = S(model='tiny'); s.load(); print('NVIDIA GPU ready: transcription will run on the GPU.')"
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Transcription cannot use a GPU on this PC (see the message above).' -ForegroundColor Yellow
    Write-Host 'Recording works normally. Transcription will only run if you choose the CPU device (very slow).' -ForegroundColor Yellow
}

if ($Model) {
    Write-Host "Downloading Whisper model '$Model' (one time)..." -ForegroundColor Cyan
    uv run python -c "import sys; from historia.transcription.whisper import FasterWhisperStt; s = FasterWhisperStt(model=sys.argv[1]); s._load(); print('model ready:', s.model_name, 'on', s.device)" $Model
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

if ($Shortcut) {
    $pythonw = Join-Path $root '.venv\Scripts\pythonw.exe'
    $link = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Historia.lnk'
    $shell = New-Object -ComObject WScript.Shell
    $s = $shell.CreateShortcut($link)
    $s.TargetPath = $pythonw
    $s.Arguments = '-m historia'
    $s.WorkingDirectory = $root
    $s.Description = 'Historia - consent-driven TTRPG session recorder'
    $s.Save()
    Write-Host "Desktop shortcut created: $link" -ForegroundColor Green
}

if ($Check) {
    uv run pytest -q
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    npm test --prefix sidecar
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

Write-Host ''
Write-Host 'Historia is installed.' -ForegroundColor Green
Write-Host '  Open the window:   uv run historia'
Write-Host '  Operator guide:    docs\operator-guide.md'
