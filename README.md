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

## Debian 13 package

You can also build a local package on Debian 13 (amd64 or arm64). You need
`dpkg`, `binutils`, `python3` and `python3-pip`. Run this as a regular user from the source folder.

    ./scripts/build-deb.py

The script builds the current source, including local edits. It takes the version
from `src/conv/__init__.py` and prints the path to the package in `dist/`.
To install or update, run `apt install ./dist/conv_VERSION_ARCH.deb` as root,
using the actual filename. For a rebuild of the same version, use `apt install --reinstall`.

The package includes `conv`, `pdf2doc`, `conv-gui` and **conv File Converter** in
the applications menu. Start the window there or run `conv --gui`. If you also
have the older installer's shortcuts, use `/usr/bin/conv` to select the package.
A local `~/.local/share/applications/conv.desktop` takes precedence over the system entry.

- **Depends** includes Tk so the window works even with `--no-install-recommends`,
  plus Python and the libraries for built-in conversions.
- **Recommends** includes LibreOffice, ffmpeg, ImageMagick, pandoc and 7zip for
  common conversions, plus xdg-utils for **Open folder**. You can skip these
  with `--no-install-recommends` and add them as needed.
- **Suggests** covers extra ebook, OCR and HEIF support (calibre, Tesseract,
  OCRmyPDF and HEIF plugins). Use `conv --doctor` to check available converters.

The build downloads wheels from PyPI and checks the hashes in `scripts/debian/wheels.txt`.
It puts pdf2docx, tkinterdnd2, PyMuPDF, pymupdf4llm, pymupdf-layout and ONNX Runtime
in `/usr/lib/conv`. Debian 13 lacks some of these packages. Its PyMuPDF is too old
and its ONNX Runtime prints errors during PDF to Markdown conversion.
The PyMuPDF wheel includes its own copies of several libraries. To update these
copies, update the wheel versions and hashes and rebuild the package.
The package leaves the system Python folders and your virtual environment alone.
For an offline build, set `PIP_NO_INDEX=1` and `PIP_FIND_LINKS` to a folder with the listed wheels.

## Optional desktop window

The Debian package already includes the window. For the other installers,
the command line works without the window. To add it, run the usual installer above,
then run the commands for your system from the conv folder.

**Debian / Ubuntu**

    sudo apt install python3-tk
    .venv/bin/python -m pip install -e ".[gui]"

**macOS** (with the installer's Homebrew Python)

    brew install python-tk@3.12
    .venv/bin/python -m pip install -e ".[gui]"

**Windows** (include Tcl/Tk when installing Python)

    .venv\Scripts\python.exe -m pip install -e ".[gui]"

Start with `conv --gui` or `conv --gui report.pdf`. For a shortcut, use the full path to
`.venv/bin/conv-gui` on Linux or macOS. On Windows, right-click
`.venv\Scripts\conv-gui.exe` in File Explorer and create a shortcut.

On Debian you can add **conv File Converter** to the applications menu once, from the conv folder.

    mkdir -p ~/.local/share/applications
    cat > ~/.local/share/applications/conv.desktop <<EOF
    [Desktop Entry]
    Type=Application
    Name=conv File Converter
    Exec="$PWD/.venv/bin/conv-gui" %F
    Icon=document-save-as
    Terminal=false
    Categories=Utility;
    EOF

Drop files into the window or click **Add files**. **Convert to** lists only formats
that the installed tools can make from every file. Use **Remove** to take selected
files out of the list. **Browse** changes the save folder for the whole batch.
It starts in the first file's folder.

Click **Convert** to run one file at a time. Double-click a row for details.
**Cancel** stops the batch and keeps finished files. **Open folder** shows the results.
Existing files are protected unless you tick **Replace existing files** for that run
(like `-y`). Even then, conv protects the inputs and reports duplicate output names.

## Update
For a Debian package, install the newer `.deb` with apt as described above.
`conv --update` prints instructions and exits with code 1. The package skips
daily checks. You can still run `conv --check-update` to check GitHub releases.

For other installs, use these commands.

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
