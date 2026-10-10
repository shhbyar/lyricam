# -*- mode: python ; coding: utf-8 -*-
# Build with:  pyinstaller packaging/lyricam.spec --noconfirm --clean     (run from the project root)
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all

root = Path(SPECPATH).parent
datas = [(str(root / "src" / "lyricam" / "assets"), "lyricam/assets")]   # fonts + icon
binaries = []
hiddenimports = []

if sys.platform == "win32":
    # pywinrt ships one small package per Windows namespace; make sure all of them are frozen in.
    for pkg in ("winrt",):
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    hiddenimports += [
        "winrt.windows.media.control",
        "winrt.windows.foundation",
        "winrt.windows.foundation.collections",
        "winrt.windows.storage.streams",
    ]
    icon = str(root / "packaging" / "windows" / "lyricam.ico")
else:
    icon = None

a = Analysis(
    [str(root / "packaging" / "entry.py")],
    pathex=[str(root / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["tkinter", "unittest", "pytest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="lyricam",
    console=False,          # no console window; with --debug, logs go to <config dir>/lyricam.log
    icon=icon,
)
# Same code, but with a console: run `lyricam-console.exe --debug` to watch the live output.
exe_console = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="lyricam-console",
    console=True,
    icon=icon,
)
coll = COLLECT(exe, exe_console, a.binaries, a.datas, name="lyricam")
