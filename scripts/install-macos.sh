#!/usr/bin/env bash
# Sets up conv on macOS: converters via Homebrew, Python bits in a venv.
# Usage: ./scripts/install-macos.sh            core + recommended tools
#        ./scripts/install-macos.sh --minimal  only what's needed for PDF/office
# Later updates: conv --update
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is needed: https://brew.sh  (then run this script again)" >&2
  exit 1
fi

FORMULAS="python@3.12"
CASKS="libreoffice"
if [[ "${1:-}" != "--minimal" ]]; then
  FORMULAS="$FORMULAS ffmpeg imagemagick libheif sevenzip pandoc tesseract"
  CASKS="$CASKS calibre"
fi

brew install $FORMULAS
for c in $CASKS; do
  brew list --cask "$c" >/dev/null 2>&1 || brew install --cask "$c"
done

PY="$(brew --prefix python@3.12)/bin/python3.12"
"$PY" -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -e '.[test]'

BIN="$(brew --prefix)/bin"   # already on PATH for Homebrew users
ln -sf "$PWD/.venv/bin/conv" "$BIN/conv"
ln -sf "$PWD/.venv/bin/pdf2doc" "$BIN/pdf2doc"
echo
.venv/bin/conv --doctor
echo
echo "Done. Run: conv FILE -t EXT   (conv --help for more, conv --update to update)"
