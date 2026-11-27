#!/usr/bin/env python3
"""Local helper: log a note, bump version, commit, and push this repo.

    python3 update_repo.py "fix odt bug"                  # commit + push
    python3 update_repo.py "add ocr" --note "OCR needs tesseract-ocr-fra for French"
    python3 update_repo.py "release" --bump minor         # 0.2.0 -> 0.3.0
    python3 update_repo.py "wip" --no-push                # commit only
    python3 update_repo.py --status                       # just show what changed

--note appends a dated line to docs/CONTEXT.md (the project memory).
This file is gitignored, so it never gets committed itself.
"""
import argparse, datetime, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def git(*args, check=True):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    if check and r.returncode != 0:
        sys.exit(f"git {' '.join(args)} failed:\n{r.stderr.strip() or r.stdout.strip()}")
    return r.stdout.strip()


def add_note(text):
    f = ROOT / "docs" / "CONTEXT.md"
    line = f"- {datetime.date.today()}: {text}\n"
    body = f.read_text()
    f.write_text(body if body.endswith("\n") else body + "\n")
    with f.open("a") as fh:
        fh.write(line)
    print(f"noted in docs/CONTEXT.md: {text}")


def bump(kind):
    pp = ROOT / "pyproject.toml"
    m = re.search(r'^version = "(\d+)\.(\d+)\.(\d+)"', pp.read_text(), re.M)
    if not m:
        sys.exit("could not find version in pyproject.toml")
    a, b, c = map(int, m.groups())
    old = f"{a}.{b}.{c}"
    new = {"major": f"{a+1}.0.0", "minor": f"{a}.{b+1}.0", "patch": f"{a}.{b}.{c+1}"}[kind]
    for path in (pp, ROOT / "src" / "pdf2doc" / "__init__.py"):
        if path.exists():
            path.write_text(path.read_text().replace(old, new))
    print(f"version {old} -> {new}")
    return new


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("message", nargs="?", help="commit message")
    p.add_argument("--note", help="add a dated line to docs/CONTEXT.md")
    p.add_argument("--bump", choices=("patch", "minor", "major"))
    p.add_argument("--no-push", action="store_true")
    p.add_argument("--status", action="store_true", help="show changes and exit")
    a = p.parse_args()

    if git("rev-parse", "--is-inside-work-tree", check=False) != "true":
        sys.exit("not a git repo")
    if a.status:
        print(git("status", "--short") or "nothing changed"); return
    if not a.message:
        p.error("commit message required")

    if a.note:
        add_note(a.note)
    msg = a.message
    if a.bump:
        msg = f"v{bump(a.bump)}: {msg}"

    git("add", "-A")
    changes = git("status", "--short")
    if not changes:
        sys.exit("nothing to commit")
    print(changes)
    git("commit", "-m", msg)
    print(f"committed: {msg}")

    if a.no_push:
        return
    if not git("remote"):
        sys.exit("committed, but no remote set. Run: git remote add origin <url>")
    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    has_upstream = subprocess.run(["git", "rev-parse", "--abbrev-ref", "@{u}"], cwd=ROOT,
                                  capture_output=True).returncode == 0
    if has_upstream:
        git("pull", "--rebase")
        git("push")
    else:
        git("push", "-u", "origin", branch)
    print("pushed")


if __name__ == "__main__":
    main()
