"""Build on Debian 13 amd64. Supply a type-2 AppImage for its generic runtime."""
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys
import tempfile

project = Path(__file__).resolve().parent
donor = Path(sys.argv[1]).resolve()
offset = int(subprocess.check_output([donor, "--appimage-offset"]))
with donor.open("rb") as stream:
    runtime = stream.read(offset)
    assert runtime[8:11] == b"AI\x02" and stream.read(4) == b"hsqs"
out = project / "DriveScope-x86_64.AppImage"
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp) / "DriveScope.AppDir"
    lib = root / "usr/lib"
    binary = root / "usr/bin"
    binary.mkdir(parents=True)
    lib.mkdir()
    shutil.copy2("/usr/bin/python3.13", binary)
    shutil.copy2("/usr/bin/lsblk", binary)
    stdlib = lib / "python3.13"
    shutil.copytree("/usr/lib/python3.13", stdlib, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "sitecustomize.py", "config-3.13*", "test", "tests"))
    bindings = lib / "bindings/PyQt6"
    bindings.mkdir(parents=True)
    pyqt = Path("/usr/lib/python3/dist-packages/PyQt6")
    for pattern in ("__init__.py", "sip*.so", "QtCore*.so", "QtGui*.so", "QtWidgets*.so"):
        for source in pyqt.glob(pattern):
            shutil.copy2(source, bindings)
    plugins = Path("/usr/lib/x86_64-linux-gnu/qt6/plugins")
    for name in ("platforms/libqxcb.so", "platforms/libqoffscreen.so", "platforms/libqwayland-generic.so",
                 "wayland-shell-integration/libxdg-shell.so", "wayland-decoration-client"):
        source, target = plugins/name, lib/"plugins"/name
        target.parent.mkdir(exist_ok=True, parents=True)
        if source.is_dir():
            shutil.copytree(source, target)
        else:
            shutil.copy2(source, target)
    # ldd resolves the transitive dependencies for each executable, extension and plugin.
    excluded = {"libc.so.6", "libpthread.so.0", "libdl.so.2", "librt.so.1", "libm.so.6", "libutil.so.1",
                "libresolv.so.2", "libanl.so.1"}
    for elf in [*binary.iterdir(), *lib.rglob("*.so")]:
        deps = subprocess.check_output(["ldd", elf], text=True)
        if "not found" in deps:
            raise RuntimeError(deps)
        for filename, path in re.findall(r"(\S+) => (/\S+) ", deps):
            dest = lib / filename
            if filename not in excluded and not dest.exists():
                shutil.copy2(path, dest)
    for name in ("monitor.py", "drivescope.py"):
        shutil.copy2(project/name, root/name)
    (root/"AppRun").write_text("""#!/bin/sh
set -eu
base=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
export PATH="$base/usr/bin:$PATH"
export PYTHONHOME="$base/usr"
export PYTHONPATH="$base/usr/lib/bindings"
export PYTHONNOUSERSITE=1
export LD_LIBRARY_PATH="$base/usr/lib"
export QT_PLUGIN_PATH="$base/usr/lib/plugins"
unset QT_QPA_PLATFORMTHEME
exec "$base/usr/bin/python3.13" -BS "$base/drivescope.py" "$@"
""")
    (root/"AppRun").chmod(0o755)
    (root/"drivescope.desktop").write_text("[Desktop Entry]\nType=Application\nName=DriveScope\nExec=AppRun\nIcon=drivescope\nCategories=System;Monitor;\n")
    (root/"drivescope.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect x="3" y="8" width="58" height="48" rx="10" fill="#162028"/><path d="M10 36h10l6-14 9 24 6-14h13" fill="none" stroke="#00e5ff" stroke-width="4"/></svg>')
    (root/".DirIcon").symlink_to("drivescope.svg")
    image = Path(tmp)/"data.squashfs"
    subprocess.run(["mksquashfs", root, image, "-comp", "zstd", "-noappend", "-no-progress", "-processors", "3", "-all-root"], check=True)
    staged = out.with_suffix(".AppImage.tmp")
    with staged.open("wb") as stream, image.open("rb") as fs:
        stream.write(runtime)
        shutil.copyfileobj(fs, stream)
    staged.chmod(0o755)
    staged.replace(out)
