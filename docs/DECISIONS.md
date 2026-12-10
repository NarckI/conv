# Decisions log

| Date | Decision | Why |
|------|----------|-----|
| 2026-11-27 | Python + pdf2docx | Best open-source layout fidelity, pip-installable |
| 2026-11-27 | ODT via LibreOffice from DOCX | Avoids a second PDF parser; LO already handles DOCX->ODT well |
| 2026-11-27 | venv install script | Debian 12+ blocks system-wide pip (PEP 668) |
| 2026-11-27 | CLI first, GUI later | Fastest to a working tool |
| 2026-12-10 | Generalise to `conv`: backends + cheapest-route graph | One CLI for any format; new tools are one class each |
| 2026-12-10 | Keep repo folder and `pdf2doc` command | Renaming the folder would break the editable venv and the old command |
| 2026-12-10 | Family rules + DENY list in router | Unrestricted routing found junk chains (png -> gif -> mp4 -> mp3) |
| 2026-12-10 | Archives and data via stdlib, not 7z for everything | No extra deps; safe extraction (`filter="data"`) |
