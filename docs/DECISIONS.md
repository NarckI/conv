# Decisions log

| Date | Decision | Why |
|------|----------|-----|
| 2026-11-27 | Python + pdf2docx | Best open-source layout fidelity, pip-installable |
| 2026-11-27 | ODT via LibreOffice from DOCX | Avoids a second PDF parser; LO already handles DOCX->ODT well |
| 2026-11-27 | venv install script | Debian 12+ blocks system-wide pip (PEP 668) |
| 2026-11-27 | CLI first, GUI later | Fastest to a working tool |
