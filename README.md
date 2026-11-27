# pdf2doc

Command-line PDF to DOCX / ODT converter for Debian.

## Install
    ./scripts/install-debian.sh

## Use
    .venv/bin/pdf2doc report.pdf                 # -> report.docx
    .venv/bin/pdf2doc report.pdf -f odt          # -> report.odt
    .venv/bin/pdf2doc *.pdf -f odt -o converted/ # batch

Read `docs/` before changing anything.
