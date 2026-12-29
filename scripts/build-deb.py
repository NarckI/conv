#!/usr/bin/python3 -I
"""Build a local Debian 13 package from this tree, without root or a checkout venv."""
import argparse
import gzip
import os
import runpy
import shutil
import subprocess
import tempfile
import tomllib
from email.utils import formatdate
from pathlib import Path
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
DEBIAN = ROOT / "scripts/debian"
SOURCE = ROOT / "src/conv"
TKDND = {"amd64": "linux-x64", "arm64": "linux-arm64"}
MAINTAINER = "NarckI <NarckI@users.noreply.github.com>"

# Resolve the private modules relative to the launcher so dpkg-deb -x works too.
# The window starts workers with multiprocessing.spawn, which re-runs this file.
LAUNCHER = """#!/usr/bin/python3 -I
import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib/conv"))
    from {module} import {function}
    sys.exit({function}())
"""


def unpack_wheels(lib, arch, wheels):
    # Only download the pinned wheels. Debian supplies the remaining dependencies.
    subprocess.run(["/usr/bin/python3", "-I", "-m", "pip", "--disable-pip-version-check",
                    "download", "--dest", wheels, "--no-deps", "--only-binary=:all:",
                    "--require-hashes", "-r", DEBIAN / "wheels.txt"], check=True)
    for path in wheels.glob("*.whl"):
        with ZipFile(path) as wheel:
            for name in wheel.namelist():
                # Debian 13 uses Tk 8.6. Keep only its native TkDND build.
                if name.startswith("tkinterdnd2/tkdnd/") and not name.startswith(f"tkinterdnd2/tkdnd/{TKDND[arch]}/"):
                    continue
                # No development headers, model preparation tools or stale manifests.
                if name.startswith(("pymupdf/mupdf-devel/", "onnxruntime/quantization/")):
                    continue
                if name.endswith(".dist-info/RECORD"):
                    continue
                wheel.extract(name, lib)
    for binary in lib.rglob("*.so*"):
        subprocess.run(["strip", "--strip-unneeded", binary], check=True)


def install_docs(share, lib, arch, version):
    manual = share / "man/man1"
    manual.mkdir(parents=True)
    (manual / "conv.1.gz").write_bytes(gzip.compress((DEBIAN / "conv.1").read_bytes(), mtime=0))
    for alias in ("conv-gui", "pdf2doc"):
        (manual / f"{alias}.1.gz").symlink_to("conv.1.gz")

    doc = share / "doc/conv"
    doc.mkdir(parents=True)
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    date = formatdate(int(epoch) if epoch else None, localtime=True)
    changelog = (f"conv ({version}) trixie; urgency=medium\n\n"
                 "  * Local build of the command line tools and desktop window.\n\n"
                 f" -- {MAINTAINER}  {date}\n")
    (doc / "changelog.gz").write_bytes(gzip.compress(changelog.encode(), mtime=0))
    with (doc / "copyright").open("w") as out:
        out.write((ROOT / "LICENSE").read_text())
        for license_file in sorted(lib.glob("*.dist-info/licenses/*")):
            out.write(f"\n\n{license_file.parents[1].name}:\n{license_file.read_text()}\n")
        out.write("\nONNX Runtime terms and notices are in /usr/lib/conv/onnxruntime/LICENSE and ThirdPartyNotices.txt\n")
        out.write(f"\nTkDND terms are in /usr/lib/conv/tkinterdnd2/tkdnd/{TKDND[arch]}/tkdnd.tcl\n")


def stage(root, arch, version):
    lib = root / "usr/lib/conv"
    unpack_wheels(lib, arch, root.parent / "wheels")
    for src in SOURCE.rglob("*.py"):
        dst = lib / "conv" / src.relative_to(SOURCE)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    (lib / "conv/deb-installed").write_text("Managed by apt.\n")

    commands = root / "usr/bin"
    commands.mkdir()
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    for name, entry in (project["scripts"] | project["gui-scripts"]).items():
        module, function = entry.split(":")
        launcher = commands / name
        launcher.write_text(LAUNCHER.format(module=module, function=function))
        launcher.chmod(0o755)

    share = root / "usr/share"
    for dest in ("applications/conv.desktop", "icons/hicolor/scalable/apps/conv.svg"):
        path = share / dest
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(DEBIAN / path.name, path)

    install_docs(share, lib, arch, version)
    size = sum((p.lstat().st_size + 1023) // 1024 if p.is_file() else 1 for p in root.rglob("*"))
    control = (DEBIAN / "control").read_text().format(version=version, arch=arch, size=size, maintainer=MAINTAINER)
    (root / "DEBIAN").mkdir()
    (root / "DEBIAN/control").write_text(control)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=ROOT / "dist", help="output directory (default: dist)")
    args = parser.parse_args()
    arch = subprocess.check_output(["dpkg", "--print-architecture"], text=True).strip()
    if arch not in TKDND:
        parser.error("the bundled wheels need an amd64 or arm64 build host")
    version = runpy.run_path(SOURCE / "__init__.py")["__version__"]
    os.umask(0o022)
    args.output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="conv-deb-") as tmp:
        root = Path(tmp) / "package"
        stage(root, arch, version)
        subprocess.run(["dpkg-deb", "--build", "--root-owner-group", "--threads-max=2",
                        "-Zgzip", root, args.output], check=True)


if __name__ == "__main__":
    main()
