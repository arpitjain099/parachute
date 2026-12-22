#!/bin/sh
# Freezes the Python server into one executable for the Mac app.
# Output: app/src-tauri/binaries/voice-agent-server-<target triple>, and va-mac-cua-<target triple>
# (app control, from app/build-mac-cua.sh).
set -eu
cd "$(dirname "$0")/.."

PY=.venv/bin/python
if [ ! -x "$PY" ]; then
  echo "Run ./scripts/setup.sh first (it creates .venv)." >&2
  exit 1
fi
if ! "$PY" -c "import PyInstaller" 2>/dev/null; then
  uv pip install --python "$PY" "pyinstaller==6.22.3"
fi

TRIPLE="$(rustc -vV | sed -n 's/^host: //p')"
OUT=app/src-tauri/binaries
WORK=app/.build/pyinstaller
mkdir -p "$OUT" "$WORK"

# The EventKit calendar helper ships inside the server as prototype/bin/va-calendar.
swiftc -O -o "$WORK/va-calendar" prototype/helpers/calendar.swift
# The session listener (mic, pauses, Right Option tap) ships the same way as prototype/bin/va-listen.
swiftc -O -o "$WORK/va-listen" prototype/helpers/listen.swift

"$PY" -m PyInstaller --noconfirm --clean --onefile \
  --name voice-agent-server \
  --distpath "$WORK/dist" --workpath "$WORK/work" --specpath "$WORK" \
  --paths . \
  --collect-submodules prototype \
  --collect-data dateparser \
  --collect-data certifi \
  --add-data "$PWD/prototype/applescript:prototype/applescript" \
  --add-data "$PWD/prototype/prompts:prototype/prompts" \
  --add-data "$PWD/prototype/web:prototype/web" \
  --add-data "$PWD/prototype/skills/gmail_rows.js:prototype/skills" \
  --add-data "$PWD/prototype/skills/gmail_attach.js:prototype/skills" \
  --add-data "$PWD/models.json:." \
  --add-binary "$PWD/$WORK/va-calendar:prototype/bin" \
  --add-binary "$PWD/$WORK/va-listen:prototype/bin" \
  app/server_entry.py

cp "$WORK/dist/voice-agent-server" "$OUT/voice-agent-server-$TRIPLE"
echo "Built $OUT/voice-agent-server-$TRIPLE"

# App control: mac-cua, frozen with its own Python 3.13. The server starts it from next to itself.
./app/build-mac-cua.sh
