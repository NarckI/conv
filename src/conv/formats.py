"""File-extension helpers: aliases, compound suffixes and format families."""
from pathlib import Path

# alias -> canonical name used for routing
ALIASES = {
    "jpeg": "jpg", "jpe": "jpg", "tif": "tiff", "htm": "html", "xhtml": "html",
    "markdown": "md", "yml": "yaml", "tgz": "tar.gz", "tbz2": "tar.bz2", "tbz": "tar.bz2",
    "txz": "tar.xz", "heif": "heic", "mpg": "mpeg", "text": "txt", "jfif": "jpg",
    "oga": "ogg", "aif": "aiff", "pps": "ppt", "ppsx": "pptx", "midi": "mid",
}

COMPOUND = ("tar.gz", "tar.bz2", "tar.xz")

# Nodes that are too lossy to pass through on the way to something else.
NO_INTERMEDIATE = {"txt"}

FAMILIES = {
    "document": "doc docx docm odt ott rtf txt html wpd wps fodt pages md rst tex org epub ipynb typ adoc textile".split(),
    "spreadsheet": "xls xlsx xlsm ods fods csv tsv numbers dbf".split(),
    "presentation": "ppt pptx odp fodp key".split(),
    "drawing": "odg vsd vsdx cdr pub".split(),
    "pdf": ["pdf"],
    "image": "png jpg webp bmp gif tiff ico tga ppm pgm pbm pnm avif heic jxl psd xcf svg qoi jp2 pcx dds exr hdr".split(),
    "video": "mp4 mkv webm mov avi flv wmv m4v mpeg ts 3gp ogv".split(),
    "audio": "mp3 wav flac ogg opus m4a aac wma aiff mid".split(),
    "ebook": "epub mobi azw3 azw fb2 xps lit pdb".split(),
    "comic": "cbz cbr".split(),  # page images only: no text to turn into a document
    "archive": "zip 7z rar tar tar.gz tar.bz2 tar.xz".split(),
    "data": "json yaml toml csv tsv jsonl xml".split(),
}

_FAMILIES_OF = {e: frozenset(f for f, exts in FAMILIES.items() if e in exts)
                for all_exts in FAMILIES.values() for e in all_exts}


def canon(ext: str) -> str:
    ext = ext.lower().lstrip(".")
    return ALIASES.get(ext, ext)


def split_name(path: Path) -> tuple[str, str]:
    """Return (stem, ext) handling compound suffixes like .tar.gz. ext is as written (lowercase)."""
    name = path.name
    low = name.lower()
    for c in COMPOUND:
        if low.endswith("." + c) and len(name) > len(c) + 1:
            return name[: -len(c) - 1], c
    suf = path.suffix
    if not suf:
        return name, ""
    return name[: -len(suf)], suf[1:].lower()


def families(ext: str) -> frozenset[str]:
    """Every family a format belongs to (csv is both a spreadsheet and data)."""
    return _FAMILIES_OF.get(canon(ext), frozenset({"other"}))


def family(ext: str) -> str:
    """The first family of a format, for grouping in lists."""
    fams = families(ext)
    return next((f for f in FAMILIES if f in fams), "other")
