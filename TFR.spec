# -*- mode: python ; coding: utf-8 -*-
#
# PyInstaller build settings for TFR-Wizard.exe. Run it through build.ps1.
# It is the release download: opened, it sets TFR up, and setup copies it into
# the Startup folder as TFR.exe, where the same file runs as the tray app.
# Everything about what goes into the .exe is decided here.

import re
from pathlib import Path

from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable,
    VarFileInfo, VarStruct, VSVersionInfo)


PROJECT = Path(SPECPATH)

# The version comes from __version__ in TFR.py, so it is written in one place only
VERSION = re.search(r'__version__ = "([\d.]+)"',
                    (PROJECT / "TFR.py").read_text(encoding="utf-8")).group(1)
VERSION_NUMBERS = tuple(int(n) for n in VERSION.split("."))
VERSION_NUMBERS += (0,) * (4 - len(VERSION_NUMBERS))


# =========================
# Left out of the .exe
# =========================

# Modules TFR never uses
EXCLUDED_MODULES = [
    "numpy",        # Optional in Pillow, very large
    "PIL._avif",    # AVIF images (about 8 MB)
    "PIL._webp",    # WebP images
    "ssl",          # Network encryption. Together with _ssl and _hashlib this
    "_ssl",         #   also leaves out OpenSSL (about 6 MB)
    "_hashlib",     # Python falls back to its own built-in hash functions
]

# Tcl/Tk data TFR never uses. A one-file .exe unpacks every file on each start,
# so fewer files also means a faster start.
UNUSED_TCL_TK_DATA = (
    "_tcl_data/tzdata/",    # Time zones for Tcl's date commands (600+ files)
    "_tcl_data/msgs/",      # Date formats for Tcl's date commands
    "_tk_data/msgs/",       # Translations of Tk's built-in dialogs
    "_tk_data/images/",     # Tk sample images
)


# =========================
# Build
# =========================

a = Analysis(
    [str(PROJECT / "TFR.py")],
    datas=[(str(PROJECT / "logo.ico"), ".")],  # The setup window's icon
    excludes=EXCLUDED_MODULES,
    optimize=2,  # Leave out docstrings and asserts
)

a.datas = [
    entry for entry in a.datas
    if not entry[0].replace("\\", "/").startswith(UNUSED_TCL_TK_DATA)
]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="TFR-Wizard",
    icon=str(PROJECT / "logo.ico"),
    console=False,
    upx=False,  # UPX-packed files are often flagged by antivirus software
    # Shown in the .exe's Properties > Details
    version=VSVersionInfo(
        ffi=FixedFileInfo(filevers=VERSION_NUMBERS, prodvers=VERSION_NUMBERS),
        kids=[
            StringFileInfo([StringTable("040904B0", [
                StringStruct("CompanyName", "Raz Dahan"),
                # Also the process name in Task Manager. (The notification
                # header comes from APP_NAME in TFR.py.)
                StringStruct("FileDescription", "TFR"),
                StringStruct("FileVersion", VERSION),
                StringStruct("InternalName", "TFR"),
                StringStruct("LegalCopyright", "MIT License"),
                StringStruct("OriginalFilename", "TFR-Wizard.exe"),
                StringStruct("ProductName", "TFR"),
                StringStruct("ProductVersion", VERSION),
            ])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    ),
)
