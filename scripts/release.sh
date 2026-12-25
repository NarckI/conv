#!/usr/bin/env bash
# Publish a GitHub release; `conv --update` installs the latest one.
# Usage: ./scripts/release.sh 0.4.0 ["optional notes"]
# Sets __version__, runs the tests, commits, tags vX.Y.Z, pushes, creates the release with gh.
set -euo pipefail
cd "$(dirname "$0")/.."

VER="${1:?usage: scripts/release.sh X.Y.Z [notes]}"
VER="${VER#v}"
TAG="v$VER"
[[ "$VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "version must look like 1.2.3" >&2; exit 1; }
[[ "$(git rev-parse --abbrev-ref HEAD)" == "main" ]] || { echo "switch to main first" >&2; exit 1; }
[[ -z "$(git status --porcelain --untracked-files=no)" ]] || { echo "commit your changes first" >&2; exit 1; }
git rev-parse -q --verify "refs/tags/$TAG" >/dev/null && { echo "$TAG already exists" >&2; exit 1; }

PREV="$(git describe --tags --abbrev=0 2>/dev/null || true)"
trap 'git checkout -q -- src/conv/__init__.py' ERR   # failed tests must not leave the version bumped
sed -i.bak -E "s/^__version__ = \".*\"/__version__ = \"$VER\"/" src/conv/__init__.py && rm -f src/conv/__init__.py.bak
.venv/bin/python -m pytest -q
trap - ERR

if ! git diff --quiet src/conv/__init__.py; then
  git commit -qm "Release $TAG" src/conv/__init__.py
fi
git tag -a "$TAG" -m "conv $TAG"
git push -q origin main "$TAG"

NOTES="${2:-}"
if [[ -z "$NOTES" ]]; then
  RANGE="${PREV:+$PREV..}$TAG"
  NOTES="$(git log --no-merges --pretty='- %s' "$RANGE" | grep -v "^- Release v" || true)"
fi
NOTES="$NOTES

Update an existing install with \`conv --update\`."
gh release create "$TAG" --title "conv $TAG" --notes "$NOTES"
echo "Released $TAG"
