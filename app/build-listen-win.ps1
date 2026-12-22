# Builds the Windows microphone listener (prototype/helpers/listen_win) and stages it as
# va-listen.exe so session.py and the packaged app find it. Windows counterpart of the
# swiftc build that session.py runs on macOS. Needs the Rust toolchain (https://rustup.rs).
#   Staged to: prototype/bin/va-listen.exe (bundled next to the server) and
#              app/src-tauri/binaries if you also want it beside the app.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$manifest = Join-Path $root "prototype\helpers\listen_win\Cargo.toml"

cargo build --release --manifest-path $manifest
$built = Join-Path $root "prototype\helpers\listen_win\target\release\va-listen.exe"
if (-not (Test-Path $built)) { throw "cargo finished but $built was not produced" }

$bin = Join-Path $root "prototype\bin"
New-Item -ItemType Directory -Force -Path $bin | Out-Null
Copy-Item $built (Join-Path $bin "va-listen.exe") -Force
Write-Host "Staged $bin\va-listen.exe"
