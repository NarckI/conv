#!/usr/bin/env bash
# Sets up pdf2doc on Debian/Ubuntu. Uses a venv because of PEP 668.
set -euo pipefail
sudo apt update
sudo apt install -y python3 python3-venv python3-pip libreoffice-writer
python3 -m venv .venv
.venv/bin/pip install -e .
echo "Done. Run: .venv/bin/pdf2doc file.pdf -f odt"
