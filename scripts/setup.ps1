# One-command setup for the prototype on Windows.
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Have($name) { $null -ne (Get-Command $name -ErrorAction SilentlyContinue) }

$venvPy = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
  if (Have uv) {
    uv venv --python 3.12 .venv
  } elseif (Have python) {
    python -m venv .venv
  } else {
    throw "Python 3.12+ is needed. Install it from https://www.python.org/downloads/ and run this again."
  }
}

if (Have uv) {
  uv pip install --python $venvPy -r prototype\requirements.txt
} else {
  & $venvPy -m pip install --upgrade pip
  & $venvPy -m pip install -r prototype\requirements.txt
}

# Optional Windows capability packages. Each has a fallback, so these are not required, but
# they unlock Credential Manager, the Recycle Bin, Explorer selection, volume and toasts.
# setuptools is listed because win10toast imports pkg_resources at import time, which is
# gone from recent Python unless setuptools is present. Install through uv when available:
# a uv-created venv has no pip, so `& $venvPy -m pip` fails with "No module named pip".
if (Have uv) {
  uv pip install --python $venvPy keyring send2trash pywin32 pycaw comtypes win10toast setuptools
} else {
  & $venvPy -m pip install keyring send2trash pywin32 pycaw comtypes win10toast setuptools
}

Write-Host ""
Write-Host "Python environment ready."
Write-Host "Next steps:"
Write-Host "  1. Install Ollama (https://ollama.com), then:   ollama pull qwen3:4b-instruct"
Write-Host "  2. Voice mode needs a speech model:             pip install faster-whisper  (or install Handy)"
Write-Host "  3. To package the desktop app:                  see docs\windows\build.md"
Write-Host "  4. Configure and run the agent:                 .\va.cmd setup"
