# Project context (read this first)

**What:** `conv`, a CLI that converts files between formats by routing through local tools.
Started as `pdf2doc` (PDF -> DOCX/ODT); the folder is now `~/Applications/conv` (renamed 2026-12-10); the GitHub repo is still `NarckI/pdf2doc` and the `pdf2doc` command stays as an alias.
**Target OS:** Debian 13. Python >= 3.11, venv in `.venv` (PEP 668).
**Status:** v0.2.0. CLI works and is tested on real files. No GUI yet.

## Run / test
- `./scripts/install-debian.sh` (apt + venv + symlinks `~/.local/bin/conv`, `pdf2doc`)
- Dev: `.venv/bin/pip install -e '.[test]'`, then `.venv/bin/python -m pytest -q`
- `conv --doctor` shows which backends are available.

## How it works
- `src/conv/backends/*.py`: one class per tool. Each says whether it is `available()`, which
  `edges()` (src ext -> dst ext, cost) it offers, and how to `convert(src, dst, opts)`.
  Registered in `backends/__init__.py` (`ALL`).
- `router.py`: Dijkstra over extensions, max 3 hops, +0.25 per hop. Rules: no passing through
  `txt` (lossy); multi-output edges (PDF -> page images) only as the last step; intermediate
  formats must be in the src or dst family, or be `pdf`; DENY list blocks junk family pairs
  (image->document, image->audio, image->video, video->pdf, ...). Direct edges always allowed.
- `engine.py`: runs a route in a temp dir, step by step, then moves results to the output dir
  (`stem.ext`, or `stem-01.ext ...` for multiple pages). Aliases (`jpeg`, `tgz`, ...) are
  symlinked to canonical names for the backends; the user's spelling is used for output.
- `formats.py`: aliases, compound suffixes (`tar.gz`), families.
- `cli.py`: argparse, thread pool (`-j`), `--formats`, `--doctor`, list mode, `pdf2doc` alias.

## Backend notes
- LibreOffice: one profile dir per concurrent job in `~/.cache/conv/lo-profile-N` (parallel runs
  on one profile collide). HTML is imported with `HTML (StarWriter)` so it can export DOCX.
  CSV/TSV are read and written as UTF-8.
- PyMuPDF and pdf2docx are not thread-safe: guarded by `MUPDF_LOCK`.
- pymupdf4llm prints notes via `pymupdf.message`; we swap `pymupdf._g_out_message` during the call.
- ImageMagick formats are read from `magick -list format` at startup. Non-animated targets take
  frame `[0]`; JPG/BMP get a white background for transparency; ICO is multi-size.
- ffmpeg: H.264/AAC for mp4/mkv/mov, VP9/Opus for webm, encoders missing from the build are
  dropped. Always re-encodes (no stream copy yet).
- pandoc, calibre and tesseract backends are written but **untested** (not installed yet).
  python-markdown is the md -> html fallback, active only while pandoc is missing.

## TODO / ideas
- [ ] Install pandoc/calibre/tesseract and test those backends
- [ ] `--ocr` flag for scanned PDFs (ocrmypdf)
- [ ] ffmpeg: stream copy when codecs already fit the target container (fast remux)
- [ ] "No route" errors that name the tool to install (needs static edge lists)
- [ ] Quality options (`--crf`, `--quality`, resize)
- [ ] GUI (drag-and-drop), then maybe a .deb package
