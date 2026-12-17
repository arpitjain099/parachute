"""Entry point for the frozen server inside the Mac app (PyInstaller)."""
import sys

from prototype.__main__ import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["serve"]))
