"""Entry point for the frozen server inside the desktop app (PyInstaller)."""
import os
import sys

# A PyInstaller onefile binary carries no system OpenSSL cert path, so every HTTPS
# request (the GitHub update check and any cloud model provider) fails verification.
# Point ssl at certifi's bundled CA file before anything opens a connection. This only
# matters in the frozen app; run from source, the system certs already work.
try:
    import certifi

    os.environ.setdefault("SSL_CERT_FILE", certifi.where())
    os.environ.setdefault("SSL_CERT_DIR", os.path.dirname(certifi.where()))
except Exception:
    pass

from prototype.__main__ import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:] or ["serve"]))
