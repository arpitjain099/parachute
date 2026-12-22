# Freezes the Python server into one executable for the Windows app, the Windows counterpart
# of app/build-server.sh.
#   Output: app/src-tauri/binaries/voice-agent-server-<target triple>.exe, and
#           va-uia-<target triple>.exe (app control, from app/build-uia.ps1).
# Needs .venv (scripts/setup.ps1), the Rust toolchain, and the .NET 8 SDK (for the UIA bridge).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) { throw "Run scripts\setup.ps1 first (it creates .venv)." }
# Install PyInstaller if the venv does not have it. A uv-created venv ships without
# pip, so prefer `uv pip install` (as build-server.sh does); fall back to pip only
# when uv is absent. Verify afterwards so a failed install stops here with a clear
# message instead of a confusing "file not found" when the freeze produces nothing.
#
# The probe is wrapped: when PyInstaller is missing, `python -c "import PyInstaller"`
# writes a traceback to stderr, and under Windows PowerShell 5.1 with
# $ErrorActionPreference = "Stop" that native-command stderr becomes a terminating
# error, killing the script before the install block below can run. try/catch keeps it
# to a plain $LASTEXITCODE check.
function Test-PyInstaller {
  try { & $py -c "import PyInstaller" 2>$null; return ($LASTEXITCODE -eq 0) } catch { return $false }
}
if (-not (Test-PyInstaller)) {
  if (Get-Command uv -ErrorAction SilentlyContinue) { & uv pip install --python $py "pyinstaller==6.22.3" }
  else { & $py -m pip install "pyinstaller==6.22.3" }
  if (-not (Test-PyInstaller)) { throw "PyInstaller is not available in $py and could not be installed." }
}

$triple = (rustc -vV | Select-String '^host: ').ToString().Split(' ')[1]
$out  = Join-Path $root "app\src-tauri\binaries"
$work = Join-Path $root "app\.build\pyinstaller"
New-Item -ItemType Directory -Force -Path $out, $work | Out-Null

# The session listener (mic, pauses, Right Alt tap) ships inside the server as
# prototype/bin/va-listen.exe. On Windows add-data and add-binary use ';' as the separator.
& (Join-Path $root "app\build-listen-win.ps1")
$listen = Join-Path $root "prototype\bin\va-listen.exe"

& $py -m PyInstaller --noconfirm --clean --onefile `
  --name voice-agent-server `
  --distpath "$work\dist" --workpath "$work\work" --specpath "$work" `
  --paths . `
  --collect-submodules prototype `
  --collect-data dateparser `
  --collect-data certifi `
  --add-data "$root\prototype\prompts;prototype\prompts" `
  --add-data "$root\prototype\web;prototype\web" `
  --add-data "$root\prototype\skills\gmail_rows.js;prototype\skills" `
  --add-data "$root\prototype\skills\gmail_attach.js;prototype\skills" `
  --add-data "$root\models.json;." `
  --add-binary "$listen;prototype\bin" `
  app\server_entry.py

Copy-Item "$work\dist\voice-agent-server.exe" (Join-Path $out "voice-agent-server-$triple.exe") -Force
Write-Host "Built $out\voice-agent-server-$triple.exe"

# App control bridge (UIA), the Windows counterpart of va-mac-cua.
& (Join-Path $root "app\build-uia.ps1")
