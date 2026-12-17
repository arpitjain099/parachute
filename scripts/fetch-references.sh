#!/usr/bin/env bash
set -euo pipefail

mkdir -p references
cd references

clone() {
  if [ ! -d "$2" ]; then
    git clone --depth 1 "$1" "$2"
  fi
}

clone https://github.com/cjpais/Handy.git handy
clone https://github.com/mediar-ai/fazm.git fazm
clone https://github.com/mediar-ai/terminator.git terminator
clone https://github.com/CursorTouch/MacOS-MCP.git macos-mcp
clone https://github.com/CursorTouch/Windows-MCP.git windows-mcp
clone https://github.com/hyprcat/mac-cua.git mac-cua
clone https://github.com/steipete/macos-automator-mcp.git macos-automator-mcp
clone https://github.com/browser-use/browser-use.git browser-use
clone https://github.com/nanobrowser/nanobrowser.git nanobrowser
clone https://github.com/OpenWhispr/openwhispr.git openwhispr
clone https://github.com/browseros-ai/BrowserOS.git browseros
