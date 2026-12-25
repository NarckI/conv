#!/usr/bin/env bash
# Sets up conv on Debian/Ubuntu: converters via apt, Python bits in a venv (PEP 668).
# Usage: ./scripts/install-debian.sh            core + recommended tools
#        ./scripts/install-debian.sh --minimal  only what's needed for PDF/office
set -euo pipefail
cd "$(dirname "$0")/.."

CORE="python3 python3-venv python3-pip libreoffice-writer libreoffice-calc libreoffice-impress libreoffice-draw"
EXTRA="ffmpeg imagemagick libheif-plugins-all 7zip pandoc tesseract-ocr calibre"
pkgs="$CORE"
[[ "${1:-}" == "--minimal" ]] || pkgs="$pkgs $EXTRA"

sudo apt update
sudo apt install -y $pkgs
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "conv needs Python 3.11 or newer" >&2; exit 1; }
python3 -m venv .venv
.venv/bin/pip install -q -e '.[test]'

mkdir -p "$HOME/.local/bin"
ln -sf "$PWD/.venv/bin/conv" "$HOME/.local/bin/conv"
ln -sf "$PWD/.venv/bin/pdf2doc" "$HOME/.local/bin/pdf2doc"
echo
.venv/bin/conv --doctor
echo
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "Note: $HOME/.local/bin is not on your PATH yet; log out and in, or open a new terminal." ;;
esac
echo "Done. Run: conv FILE -t EXT   (conv --help for more, conv --update to update)"
