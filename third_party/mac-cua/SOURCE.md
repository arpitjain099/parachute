# mac-cua

- Source: https://github.com/hyprcat/mac-cua
- Commit: 362393e312de500597146b13b6f5a428462f6ce2 (release branch)
- License: Apache License 2.0, see LICENSE in this folder. Upstream ships no NOTICE file.
- Copyright: the mac-cua authors.

Voice Agent ships mac-cua as `va-mac-cua` (in `Voice Agent.app/Contents/MacOS`), a
PyInstaller build of the commit above made by `app/build-mac-cua.sh`. It runs as a separate
process and talks MCP over stdin and stdout. The build also contains mac-cua's Python
dependencies (mcp, Pillow, PyObjC and what they pull in), each under its own license.

## Changes made by Voice Agent

Applied at build time from `patches/` in this folder:

- `0001-skip-screenshots.patch` changes `app/session.py`: when the environment variable
  `MAC_CUA_SCREENSHOTS` is `0`, `get_app_state` returns the accessibility tree without a
  screenshot. The changed lines carry a "Voice Agent change" comment.
