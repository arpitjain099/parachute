import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# Keep tests away from the user's real config, logs and Handy settings.
os.environ.setdefault("VOICE_AGENT_HOME", str(ROOT / "tests" / ".tmp-home"))
