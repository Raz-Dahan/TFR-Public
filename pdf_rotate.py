"""Turn the pages of a PDF upright or sideways, with PdfCraft's command line.

PdfCraft saves an incremental update: the PDF as it was, with the new page
angles added at its end, so the drawings are not touched or compressed again.
It works on a temporary copy, and TFR adds that ending to the PDF itself. If
PdfCraft saved into the PDF, it would replace it with a new file, and File
Explorer would drop the selection after every rotation.
"""

import json
import os
import shutil
import subprocess
import tempfile
import winreg
from dataclasses import dataclass

CLI_NAME = "pdfcraft-cli.exe"
TIMEOUT_SECONDS = 120   # OneDrive may have to download the file first

PORTRAIT, LANDSCAPE = "portrait", "landscape"

# wanted: (pages to turn, degrees clockwise)
TURNS = {PORTRAIT: (LANDSCAPE, -90), LANDSCAPE: (PORTRAIT, 90)}


class PdfError(Exception):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details


@dataclass(frozen=True)
class Pages:
    """How many pages of each kind, as shown on the screen. Square pages are neither."""
    total: int = 0
    portrait: int = 0
    landscape: int = 0

    def __add__(self, other):
        return Pages(self.total + other.total, self.portrait + other.portrait,
                     self.landscape + other.landscape)

    @property
    def suggested(self):
        """Portrait if any page is landscape, otherwise landscape."""
        return PORTRAIT if self.landscape else LANDSCAPE


def find_cli():
    """PdfCraft's command line on this computer, or None.

    PdfCraft is installed for one account or for everyone. Its installer writes
    the folder in the registry of the one it was installed for.
    """
    folders = []
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, r"Software\PdfCraft") as key:
                folders.append(winreg.QueryValueEx(key, "InstallDir")[0])
        except OSError:
            pass
    folders += [os.path.expandvars(r"%LOCALAPPDATA%\Programs\ArtCraft\PdfCraft"),
                os.path.expandvars(r"%ProgramFiles%\ArtCraft\PdfCraft")]
    for folder in folders:
        path = os.path.join(str(folder), CLI_NAME)
        if os.path.isfile(path):
            return path
    return None


def _run(path, name, *steps):
    """Open the PDF at path, run the steps on it and return their results.

    name: what errors call it.
    """
    cli = find_cli()
    if cli is None:
        raise PdfError("PdfCraft was not found. Run setup again from TFR's settings to install it.")
    script = [{"tool": "doc_open", "args": {"path": path}}]
    script += [{"tool": tool, "args": {"doc": 1, **args}} for tool, args in steps]

    fd, script_path = tempfile.mkstemp(prefix="TFR-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(script, stream)
        result = subprocess.run(
            [cli, "run", "--script", script_path, "--report"],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_SECONDS, creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as e:
        raise PdfError(f"PdfCraft did not finish with {name}", str(e)) from e
    except OSError as e:
        raise PdfError("Could not run PdfCraft", str(e)) from e
    finally:
        os.unlink(script_path)

    if result.returncode != 0:
        message = (f"{name} is protected by a password" if "password" in result.stderr
                   else f"PdfCraft could not use {name}")
        raise PdfError(message, f"{path}: {result.stderr.strip()}")
    try:
        return [step["result"][0] for step in json.loads(result.stdout)["steps"][1:]]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise PdfError("PdfCraft gave an unexpected answer", f"{path}: {e!r}") from e


def count_pages(path):
    """The Pages of a PDF, with the angle each page already has taken into account."""
    info, = _run(path, os.path.basename(path), ("doc_info", {}))
    sizes = [(page["width"], page["height"]) for page in info["pages"]]
    return Pages(len(sizes), sum(w < h for w, h in sizes), sum(w > h for w, h in sizes))


def _add_ending(path, updated):
    """Add to the PDF what `updated` has after the PDF's own bytes."""
    with open(updated, "rb") as source, open(path, "r+b") as target:
        while block := target.read(1 << 20):
            if source.read(len(block)) != block:
                # PdfCraft rewrote it (a damaged PDF), or it changed meanwhile
                raise PdfError(f"{os.path.basename(path)} could not be updated. "
                               "Nothing was changed.", f"{path}: not an incremental update")
        size = target.tell()
        try:
            target.write(source.read())
            target.flush()
            os.fsync(target.fileno())
        except OSError:
            target.truncate(size)   # E.g. a full disk: back to how it was
            raise


def rotate(path, wanted):
    """Make every page PORTRAIT or LANDSCAPE. Returns how many pages were turned.

    Landscape pages turn left to become portrait, portrait pages turn right to
    become landscape, and pages that are already as wanted stay as they are.
    """
    other, degrees = TURNS[wanted]
    name = os.path.basename(path)
    if not getattr(count_pages(path), other):   # Counted now: the file may have changed
        return 0
    try:
        with tempfile.TemporaryDirectory(prefix="TFR-", ignore_cleanup_errors=True) as folder:
            copy = os.path.join(folder, "copy.pdf")
            shutil.copyfile(path, copy)
            turned, _saved = _run(
                copy, name, ("page_rotate", {"degrees": degrees, "orientation": other}),
                ("doc_save", {"full": False}))
            _add_ending(path, copy)
    except PermissionError as e:
        raise PdfError(f"{name} is open in another program or read-only. Nothing was changed.",
                       str(e)) from e
    except OSError as e:
        raise PdfError(f"Could not save {name}", f"{path}: {e}") from e
    return turned["rotated"]
