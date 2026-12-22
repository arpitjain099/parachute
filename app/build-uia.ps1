# Builds the UIA accessibility bridge (prototype/helpers/uia) into a single self-contained
# executable, the process the server starts to read and drive other apps on Windows. This is
# the Windows counterpart of app/build-mac-cua.sh.
#   Output: app/src-tauri/binaries/va-uia-<target triple>.exe
# Needs the .NET 8 SDK (https://dotnet.microsoft.com/download) and rustc (for the target triple).
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot           # repo root (this script lives in app/)
$proj = Join-Path $root "prototype\helpers\uia\Uia.csproj"
$out  = Join-Path $root "app\src-tauri\binaries"

# The Rust target triple Tauri expects on externalBin, e.g. x86_64-pc-windows-msvc.
$triple = (rustc -vV | Select-String '^host: ').ToString().Split(' ')[1]
switch -Wildcard ($triple) {
  "aarch64-*" { $rid = "win-arm64" }
  default     { $rid = "win-x64" }
}

New-Item -ItemType Directory -Force -Path $out | Out-Null
dotnet publish $proj -c Release -r $rid --self-contained true `
  -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true

$pub = Join-Path (Split-Path -Parent $proj) "bin\Release\net8.0-windows\$rid\publish\va-uia.exe"
if (-not (Test-Path $pub)) { throw "publish finished but $pub was not produced" }
Copy-Item $pub (Join-Path $out "va-uia-$triple.exe") -Force
Write-Host "Built $out\va-uia-$triple.exe"
