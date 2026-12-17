#!/usr/bin/env bash
# One-command setup for the Phase 0 prototype on macOS.
#   ./scripts/setup.sh          guided
#   ./scripts/setup.sh --yes    accept every recommended choice
set -euo pipefail
cd "$(dirname "$0")/.."

if [ "$(uname -s)" != "Darwin" ]; then
  echo "This prototype runs on macOS only (Windows comes in Phase 3)."; exit 1
fi

if ! command -v uv >/dev/null 2>&1; then
  if command -v brew >/dev/null 2>&1; then
    echo "Installing uv (Python manager, open source) with Homebrew..."
    brew install uv
  else
    echo "Need uv to set up Python. Install Homebrew from https://brew.sh or uv from https://docs.astral.sh/uv/ and run this again."
    exit 1
  fi
fi

if [ ! -x .venv/bin/python ]; then
  echo "Creating Python 3.12 environment in .venv ..."
  uv venv --python 3.12 .venv
fi
uv pip install --quiet --python .venv/bin/python -r prototype/requirements.txt

exec ./va setup "$@"
