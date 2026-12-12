# One-time setup on the Windows sim PC. Run from the repo folder:
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$py = Get-Command py -ErrorAction SilentlyContinue
if (-not $py) { throw "Python 3.10+ not found. Install it with:  winget install Python.Python.3.12" }

if (-not (Test-Path .venv)) { py -3 -m venv .venv }
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

if (-not (Test-Path omni_vision.local.json)) {
    Copy-Item omni_vision.example.json omni_vision.local.json
    Write-Host "Created omni_vision.local.json: set square_impact.launch_cmd to where square_impact.exe is."
}
& (Join-Path $PSScriptRoot "make-shortcuts.ps1")
Write-Host "Running the offline tests..."
.\.venv\Scripts\python.exe -m unittest discover -s tests
Write-Host "`nSetup done. Start it from the Omni Vision shortcut on the desktop (or the Omni Vision (demo) one to try it without the Omni)."
