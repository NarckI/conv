# conv

[![Support on Ko-fi](https://img.shields.io/badge/Ko--fi-support-FF5E5B?logo=kofi&logoColor=white)](https://ko-fi.com/narck) [![GCash / Maya](https://img.shields.io/badge/GCash%20%2F%20Maya-QR-007DFE)](.github/gcash-qr.png)

**Pinoy?** Tip via GCash or Maya: scan the [QR code](.github/gcash-qr.png) with your GCash, Maya or bank app.

Convert (almost) any file to any other format on Linux, macOS and Windows, using the tools already on the
machine (LibreOffice, ffmpeg, ImageMagick, PyMuPDF, pdf2docx, pandoc, calibre, tesseract, 7z).
When no single tool can do a conversion, conv chains them, e.g. PDF -> DOCX -> ODT.

## Screenshots

![Converting a Markdown file to DOCX, PDF and a PNG route](screenshots/convert.png)

![conv --doctor lists the converters it found](screenshots/doctor.png)

## Install
Clone the repo first (`git clone https://github.com/NarckI/conv.git && cd conv`), then:

**Debian / Ubuntu**

    ./scripts/install-debian.sh            # apt tools + venv + ~/.local/bin/conv
    ./scripts/install-debian.sh --minimal  # only PDF/office tools

**macOS** (needs [Homebrew](https://brew.sh))

    ./scripts/install-macos.sh             # brew tools + venv + conv on your PATH
    ./scripts/install-macos.sh --minimal

**Windows 10/11** (PowerShell; uses winget)

    powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1
    powershell -ExecutionPolicy Bypass -File scripts\install-windows.ps1 -Minimal

The converters (LibreOffice, ffmpeg, ImageMagick, ...) are found on PATH or in their usual
install folders (`C:\Program Files\...`, `/Applications/...`), so GUI installers work too.
`conv --doctor` lists what's missing and the exact install command for your OS.

## Update
    conv --update          # install the latest GitHub release
    conv --check-update    # only check

Updates follow [releases](https://github.com/NarckI/conv/releases), not every commit.
conv also checks GitHub once a day and prints a one-line note after a run when a newer
version is out. Turn that off with `CONV_NO_UPDATE_CHECK=1`.

## Use
    conv video.webm -t mp4               # -> video.mp4 next to the input
    conv *.heic -t jpg -o out/           # batch, 4 files in parallel (-j N)
    conv report.pdf -t docx              # PDF -> Word
    conv report.pdf -t png --dpi 200     # one PNG per page
    conv *.jpg -t jpg --resize 1600 --quality 80 -o small/   # smaller copies of pictures
    conv video.mov -t mp4 --resize x720 --crf 28             # smaller video
    conv scan.pdf -t pdf --ocr -o out/   # make a scanned PDF searchable
    conv notes.md -t pdf
    conv data.json -t xlsx
    conv photo.png                       # list what it can become
    conv report.pdf -t odt -n            # show the route, don't convert
    conv --formats                       # every supported conversion
    conv --doctor                        # installed / missing converters

Existing outputs are never overwritten unless you pass `-y`.
Two inputs that would become the same file (`a.png a.bmp -t jpg`) are reported, never silently mixed up.

Good to know:

- `--resize` takes `50%`, `1600` (width), `x1080` (height) or `1600x1200` (fit inside). It keeps the shape, never goes below 1 pixel per side, and only a percentage can enlarge.
- `--quality 1-100` is for jpg, webp, avif and heic; `--crf` is for video (lower is better and bigger). An option that would do nothing is refused.
- If a conversion needs a tool you don't have, the error says which one and how to install it.
- Video and audio that already fit the target are copied, not re-encoded (e.g. H.264 MKV -> MP4): fast, no quality loss.
- Workbooks become one CSV per sheet, multi-page TIFFs and PDFs one image per page (`name-1.png`, `name-2.png`, ...).
- Scanned PDFs are read with OCR when Tesseract is installed (`--lang` picks the language).
- `--ocr` (with `-t pdf`) adds a text layer to scanned pages, so you can search and copy the text. It needs ocrmypdf; pages that already have text stay as they are. It works on photos too: `conv page.jpg -t pdf --ocr`.
- On Linux, conv works in `/var/tmp` (disk), not `/tmp` (often RAM). Set `TMPDIR` to use another folder.

`pdf2doc FILE.pdf [-f docx|odt]` still works (old command, now an alias).

## License
[MIT](LICENSE). Note: the PDF features use [PyMuPDF](https://github.com/pymupdf/PyMuPDF), which is AGPL-3.0 (or a commercial Artifex license).
