"""Install, update and remove TFR, and what setup finds out about this computer.

The wizard installs TFR per user, with an optional Startup shortcut.

Nothing here needs admin rights. Downloads go through curl.exe, which comes
with Windows 10 and 11 (TFR is built without Python's SSL module).
"""

import ctypes
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import winreg
from ctypes import wintypes
from pathlib import Path

import psutil

import app_identity
import pdf_rotate
import wmc


log = logging.getLogger("TFR")


class InstallError(Exception):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details


# =========================
# Places
# =========================

def _folder(variable):
    return Path(os.environ.get(variable) or Path.home())


STARTUP_DIR = _folder("APPDATA") / r"Microsoft\Windows\Start Menu\Programs\Startup"
LEGACY_EXE = STARTUP_DIR / "TFR.exe"
STARTUP_LINK = STARTUP_DIR / "TFR.lnk"
INSTALLED_EXE = _folder("LOCALAPPDATA") / "Programs" / "TFR" / "TFR.exe"

# Files setup downloads or stages (settings and the log are in %APPDATA%\TFR)
LOCAL_DIR = _folder("LOCALAPPDATA") / "TFR"
DOWNLOADED_WMC = LOCAL_DIR / "WinMemoryCleaner.exe"

CURL = _folder("SystemRoot") / r"System32\curl.exe"

# Names shared by every running TFR in this Windows session
INSTANCE_MUTEX = "Local\\TFR-Tools-for-Raz"   # Held while TFR runs (one TFR at a time)
EXIT_EVENT = "Local\\TFR-Exit"                 # Setup sets it to close the running TFR
OPEN_EVENT = "Local\\TFR-Open"                 # Setup sets it to open the running TFR's panel
SETUP_MUTEX = "Local\\TFR-Setup"               # One setup window at a time
SETUP_TITLE = "TFR Setup"                      # The setup window's title
PROCESS_NAME = "tfr.exe"                       # Ended if it ignores EXIT_EVENT (older TFRs).
                                               # Not TFR-Wizard.exe: setup itself

GLIDEX_PACKAGE = "B9ECED6F.Glidex_qmba6cd70vzyy"
GLIDEX_STORE = f"ms-windows-store://pdp/?PFN={GLIDEX_PACKAGE}"
UTORRENT_PAGE = "https://www.utorrent.com/downloads/win/"
WMC_RELEASES_PAGE = "https://github.com/IgorMundstein/WinMemoryCleaner/releases"
WMC_LATEST_API = "https://api.github.com/repos/IgorMundstein/WinMemoryCleaner/releases/latest"
WMC_DOWNLOADS = "https://github.com/IgorMundstein/WinMemoryCleaner/releases/download/"

# The PdfCraft that setup installs for Rotate PDF: the version TFR was tested with, since
# its command line may change. Each Windows installer with the SHA-256 its release lists.
PDFCRAFT_VERSION = "0.23.2"
PDFCRAFT_RELEASE = f"https://github.com/storytold/pdfcraft/releases/tag/v{PDFCRAFT_VERSION}"
PDFCRAFT_DOWNLOADS = (
    f"https://github.com/storytold/pdfcraft/releases/download/v{PDFCRAFT_VERSION}/")
PDFCRAFT_SHA256 = {
    "x64": "3cef8bbf778e67c9f923d23ab8d63ca394c1fc2314bdb51a83d9248154b62512",
    "arm64": "dca09a0b0ca78c82acdc255d02cc3bace404f39f4f006c96829cb8b174e5b37e",
}
PDFCRAFT_SIZE = "about 125 MB"
MSIEXEC = _folder("SystemRoot") / r"System32\msiexec.exe"


# =========================
# Windows API
# =========================

SYNCHRONIZE = 0x00100000
EVENT_MODIFY_STATE = 0x0002
INFINITE = 0xFFFFFFFF
WAIT_OBJECT_0 = 0

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.OpenMutexW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.OpenMutexW.restype = wintypes.HANDLE
kernel32.CreateEventW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR)
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = (wintypes.HANDLE,)
kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)

ASFW_ANY = -1
SW_RESTORE = 9

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.AllowSetForegroundWindow.argtypes = (wintypes.DWORD,)
user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
user32.FindWindowW.restype = wintypes.HWND
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)

version_dll = ctypes.WinDLL("version")
version_dll.GetFileVersionInfoSizeW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD))
version_dll.GetFileVersionInfoSizeW.restype = wintypes.DWORD
version_dll.GetFileVersionInfoW.argtypes = (
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
version_dll.VerQueryValueW.argtypes = (
    ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p),
    ctypes.POINTER(wintypes.UINT))


class VS_FIXEDFILEINFO(ctypes.Structure):
    _fields_ = [(name, wintypes.DWORD) for name in (
        "dwSignature", "dwStrucVersion", "dwFileVersionMS", "dwFileVersionLS",
        "dwProductVersionMS", "dwProductVersionLS", "dwFileFlagsMask", "dwFileFlags",
        "dwFileOS", "dwFileType", "dwFileSubtype", "dwFileDateMS", "dwFileDateLS")]


def _same_file(a, b):
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _wait_until(condition, timeout):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.1)
    return True


# =========================
# This copy of TFR
# =========================

def is_frozen():
    """True for TFR.exe, False when run from source (python TFR.py)."""
    return getattr(sys, "frozen", False)


def is_installed_copy():
    """True for the installed tray application."""
    return is_frozen() and _same_file(sys.executable, INSTALLED_EXE)


def resource(name):
    """A file packed into TFR.exe (or next to TFR.py), like logo.ico."""
    return Path(getattr(sys, "_MEIPASS", Path(__file__).parent)) / name


def file_version(path):
    """The version in an .exe's Properties, e.g. "1.5.0", or None."""
    path = os.path.abspath(path)  # The version API needs backslashes
    size = version_dll.GetFileVersionInfoSizeW(path, None)
    if not size:
        return None
    data = ctypes.create_string_buffer(size)
    if not version_dll.GetFileVersionInfoW(path, 0, size, data):
        return None

    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not version_dll.VerQueryValueW(data, "\\", ctypes.byref(pointer), ctypes.byref(length)):
        return None
    info = ctypes.cast(pointer, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
    ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
    return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}"


def tfr_command(*args, exe=None):
    """The command that starts TFR: the .exe, or python TFR.py when run from source."""
    if exe is not None:
        return [str(exe), *args]
    if is_frozen():
        return [sys.executable, *args]
    return [sys.executable, str(Path(__file__).with_name("TFR.py")), *args]


def start_tfr(*args, exe=None):
    """Start TFR (or its setup, with "--setup") as a separate program."""
    command = tfr_command(*args, exe=exe)
    from_source = exe is None and not is_frozen()
    workdir = Path(__file__).parent if from_source else Path(command[0]).parent
    # Without this, a TFR.exe started from inside another one would take over
    # the first one's unpacked files, which disappear when the first one exits
    env = dict(os.environ, PYINSTALLER_RESET_ENVIRONMENT="1")
    subprocess.Popen(
        command, env=env, cwd=str(workdir), close_fds=True,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW)
    log.info("Started %s", " ".join(command))


# =========================
# The running TFR
# =========================

_handles = []  # Kept open for the whole run; Windows frees them on exit


def claim(name):
    """Create a named mutex. False if another program already holds it."""
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)    # Else it would stay held after the other one exits
        return False
    _handles.append(handle)
    return True


def tfr_is_running():
    handle = kernel32.OpenMutexW(SYNCHRONIZE, False, INSTANCE_MUTEX)
    if handle:
        kernel32.CloseHandle(handle)
        return True
    return False


def _listen(name, on_signal, once):
    """Call on_signal() (on another thread) each time another program sets the event name."""
    event = kernel32.CreateEventW(None, False, False, name)  # Resets itself
    if not event:
        log.warning("Could not listen for %s: %s", name, ctypes.WinError(ctypes.get_last_error()))
        return
    _handles.append(event)

    def wait():
        while kernel32.WaitForSingleObject(event, INFINITE) == WAIT_OBJECT_0:
            on_signal()
            if once:
                return

    threading.Thread(target=wait, name=f"listener {name}", daemon=True).start()


def listen_for_exit(on_exit):
    """Call on_exit() (on another thread) when setup asks this TFR to close."""
    def on_signal():
        log.info("Closing, as setup asked")
        on_exit()
    _listen(EXIT_EVENT, on_signal, once=True)


def listen_for_open(on_open):
    """Call on_open() (on another thread) when setup asks this TFR to open its panel."""
    _listen(OPEN_EVENT, on_open, once=False)


def _set_event(name):
    event = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, name)
    if not event:
        return False
    kernel32.SetEvent(event)
    kernel32.CloseHandle(event)
    return True


def _event_exists(name):
    event = kernel32.OpenEventW(SYNCHRONIZE, False, name)
    if event:
        kernel32.CloseHandle(event)
    return bool(event)


def open_tfr_panel():
    """Open the running TFR's panel. False if no TFR listens (an older version)."""
    # Setup has the foreground now; let TFR bring its panel in front of everything
    user32.AllowSetForegroundWindow(ASFW_ANY)
    return _set_event(OPEN_EVENT)


def focus_setup_window():
    """Bring the open setup window to the front (when setup is started a second time)."""
    hwnd = user32.FindWindowW("TkTopLevel", SETUP_TITLE)
    if hwnd:
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
    return bool(hwnd)


def close_running_tfr(timeout=10):
    """Close the TFR that runs now, if any. Returns True if one was closed.

    It is asked to exit (like choosing Exit). TFR versions from before setup
    existed do not listen, so they are ended.
    """
    if not tfr_is_running():
        return False

    if _set_event(EXIT_EVENT):
        if _wait_until(lambda: not tfr_is_running(), timeout):
            log.info("Closed the running TFR")
            return True

    me = psutil.Process()
    ours = {me.pid, me.ppid()}  # TFR.exe runs as two processes; the other one is ours
    others = [p for p in psutil.process_iter(["name", "exe"])
              if (p.info["name"] or "").lower() == PROCESS_NAME and p.pid not in ours
              and p.info["exe"] and any(_same_file(p.info["exe"], path)
                                        for path in (INSTALLED_EXE, LEGACY_EXE))]
    for process in others:
        try:
            process.terminate()
        except psutil.Error:
            pass
    psutil.wait_procs(others, timeout=5)

    if _wait_until(lambda: not tfr_is_running(), 5):
        log.info("Ended the running TFR")
        return True
    raise InstallError("TFR is still running",
                       "Choose Exit in TFR's menu, then try again")


# =========================
# What is on this computer
# =========================

def _read_registry(root, path, name):
    try:
        with winreg.OpenKey(root, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def is_asus():
    maker = _read_registry(winreg.HKEY_LOCAL_MACHINE,
                           r"HARDWARE\DESCRIPTION\System\BIOS", "SystemManufacturer")
    return isinstance(maker, str) and "asus" in maker.lower()


def glidex_installed():
    """ASUS GlideX, from the Microsoft Store, has a data folder for each user who has it."""
    return (_folder("LOCALAPPDATA") / "Packages" / GLIDEX_PACKAGE).is_dir()


def _first_file(candidates):
    for candidate in candidates:
        if candidate:
            path = Path(os.path.expandvars(str(candidate)))
            if path.is_file():
                return str(path)
    return None


def find_wmc(configured=None):
    """WinMemoryCleaner.exe on this computer, or None."""
    try:
        task = wmc.installed_action()
    except (OSError, subprocess.SubprocessError):
        task = None
    running = []
    for process in psutil.process_iter(["name", "exe"]):
        if (process.info["name"] or "").lower() == "winmemorycleaner.exe":
            running.append(process.info["exe"])

    home = Path.home()
    return _first_file([
        configured,
        task[0] if task else None,          # The one TFR already optimizes with
        *running,
        DOWNLOADED_WMC,
        wmc.DEFAULT_PATH,
        home / "Downloads" / "WinMemoryCleaner.exe",
        home / "Desktop" / "WinMemoryCleaner.exe",
        _folder("LOCALAPPDATA") / r"Microsoft\WinGet\Links\WinMemoryCleaner.exe",
        _folder("ProgramFiles") / r"WinMemoryCleaner\WinMemoryCleaner.exe",
    ])


def find_utorrent(configured=None):
    """uTorrent.exe on this computer, or None."""
    candidates = [configured]
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        location = _read_registry(
            root, r"Software\Microsoft\Windows\CurrentVersion\Uninstall\uTorrent",
            "InstallLocation")
        if isinstance(location, str) and location:
            candidates.append(Path(location) / "uTorrent.exe")
    candidates += [
        r"%APPDATA%\uTorrent\uTorrent.exe",
        r"%ProgramFiles(x86)%\uTorrent\uTorrent.exe",
        r"%ProgramFiles%\uTorrent\uTorrent.exe",
    ]
    return _first_file(candidates)


# =========================
# Download WinMemoryCleaner
# =========================

def _curl(*args, timeout):
    if not CURL.is_file():
        raise InstallError("Windows' curl.exe was not found", str(CURL))
    try:
        result = subprocess.run(
            [str(CURL), "--fail", "--silent", "--show-error", "--location",
             "--max-time", str(timeout), *args],
            capture_output=True, stdin=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW, timeout=timeout + 15)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise InstallError("The download failed", str(e)) from e
    if result.returncode != 0:
        raise InstallError("The download failed. Is the computer online?",
                           result.stderr.decode(errors="replace").strip())
    return result.stdout


def download_wmc(dest=DOWNLOADED_WMC):
    """Download the latest WinMemoryCleaner.exe from its GitHub releases.

    The file is checked against the SHA-256 that GitHub lists for it, so only
    the file its author published is kept.
    """
    try:
        return _download_wmc(Path(dest))
    except InstallError as e:
        e.details = (f"{e.details}\n\n" if e.details else "") + (
            f"It can also be downloaded from {WMC_RELEASES_PAGE} and chosen in setup.")
        raise


def _download_wmc(dest):
    try:
        release = json.loads(_curl("--header", "Accept: application/vnd.github+json",
                                   WMC_LATEST_API, timeout=30))
        asset = next(a for a in release["assets"] if a["name"] == "WinMemoryCleaner.exe")
        url, digest = asset["browser_download_url"], asset.get("digest") or ""
    except (ValueError, KeyError, TypeError, StopIteration) as e:
        raise InstallError("Could not find WinMemoryCleaner's latest release", repr(e)) from e

    if not url.startswith(WMC_DOWNLOADS) or not digest.startswith("sha256:"):
        raise InstallError("WinMemoryCleaner's latest release could not be checked",
                           f"{url} {digest}")

    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".download")
    _curl("--output", str(partial), url, timeout=180)

    actual = hashlib.sha256(partial.read_bytes()).hexdigest()
    if actual != digest.split(":", 1)[1].lower():
        partial.unlink(missing_ok=True)
        raise InstallError("The downloaded WinMemoryCleaner did not match its release",
                           f"{url}: expected {digest}, got sha256:{actual}")

    os.replace(partial, dest)
    log.info("Downloaded WinMemoryCleaner %s to %s", release.get("tag_name"), dest)
    return str(dest)


# =========================
# Install PdfCraft
# =========================

def install_pdfcraft():
    """Download PdfCraft and install it for this account, which needs no admin rights.

    Does nothing when PdfCraft is already installed, for this account or for everyone.
    """
    if pdf_rotate.find_cli():
        return
    try:
        _install_pdfcraft()
    except InstallError as e:
        e.details = (f"{e.details}\n\n" if e.details else "") + (
            f"PdfCraft can also be installed from {PDFCRAFT_RELEASE}. Then try again.")
        raise


def _install_pdfcraft():
    machine = _read_registry(
        winreg.HKEY_LOCAL_MACHINE,
        r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment", "PROCESSOR_ARCHITECTURE")
    arch = "arm64" if machine == "ARM64" else "x64"
    name = f"pdfcraft-{PDFCRAFT_VERSION}-windows-{arch}.msi"

    with tempfile.TemporaryDirectory(prefix="TFR-", ignore_cleanup_errors=True) as folder:
        package = Path(folder) / name
        _curl("--output", str(package), PDFCRAFT_DOWNLOADS + name, timeout=1800)
        actual = hashlib.sha256(package.read_bytes()).hexdigest()
        if actual != PDFCRAFT_SHA256[arch]:
            raise InstallError("The downloaded PdfCraft did not match its release",
                               f"{name}: got sha256:{actual}")
        try:
            # Only for this account, without a desktop icon or right-click menu entries
            result = subprocess.run(
                [str(MSIEXEC), "/i", str(package), "/qn", "/norestart",
                 "ALLUSERS=2", "MSIINSTALLPERUSER=1", "INSTALLDESKTOPSHORTCUT=0",
                 "INSTALLPDFCONTEXTMENU=0", "INSTALLIMAGECONTEXTMENU=0"],
                stdin=subprocess.DEVNULL, capture_output=True, timeout=900)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise InstallError("Could not install PdfCraft", str(e)) from e

    if result.returncode == 1618:   # ERROR_INSTALL_ALREADY_RUNNING
        raise InstallError("Windows is installing another program",
                           "Wait for it to finish, then try again.")
    if result.returncode not in (0, 1641, 3010) or not pdf_rotate.find_cli():  # 3010: restart later
        raise InstallError("Could not install PdfCraft",
                           f"Windows Installer returned code {result.returncode}.")
    log.info("Installed PdfCraft %s at %s", PDFCRAFT_VERSION, pdf_rotate.find_cli())


# =========================
# Install
# =========================

def existing_install():
    for candidate in (INSTALLED_EXE, LEGACY_EXE):
        if candidate.is_file():
            return candidate
    return None


def install_exe(source=None):
    """Stage beside the destination so replacing an older version is atomic."""
    INSTALLED_EXE.parent.mkdir(parents=True, exist_ok=True)
    staged = INSTALLED_EXE.with_suffix(".exe.new")
    try:
        shutil.copyfile(source or sys.executable, staged)
        deadline = time.monotonic() + 15
        while True:
            try:
                os.replace(staged, INSTALLED_EXE)
                break
            except PermissionError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.25)
    except OSError as error:
        raise InstallError("Could not install TFR", str(error)) from error
    finally:
        staged.unlink(missing_ok=True)
    log.info("Installed TFR at %s", INSTALLED_EXE)


def configure_startup(enabled, app_id):
    """Migrate the old installation only after the new app starts."""
    if enabled:
        if not STARTUP_LINK.exists():
            STARTUP_DIR.mkdir(parents=True, exist_ok=True)
            app_identity.create_shortcut(str(STARTUP_LINK), str(INSTALLED_EXE), app_id)
    else:
        STARTUP_LINK.unlink(missing_ok=True)
    LEGACY_EXE.unlink(missing_ok=True)


def start_and_wait(timeout=60, exe=None):
    """Start TFR and wait until it runs and can open its panel.

    The first start of a new TFR.exe can take a while: Windows (and antivirus
    software) check the new file before it runs.
    """
    start_tfr(exe=exe)
    if not _wait_until(tfr_is_running, timeout):
        raise InstallError("TFR did not start", "See TFR.log")
    _wait_until(lambda: _event_exists(OPEN_EVENT), 10)  # Its panel opens from now on


# =========================
# Uninstall
# =========================

def remove_folder(path):
    path = Path(path)
    if path.exists():
        try:
            shutil.rmtree(path)
        except OSError as e:
            raise InstallError(f"Could not remove {path}",
                               f"{e}. Is a file in it still open?") from e
        log.info("Removed %s", path)


def stop_file_logging():
    """Close the log file, so its folder can be removed."""
    root = logging.getLogger()
    for handler in list(root.handlers):
        if isinstance(handler, logging.FileHandler):
            root.removeHandler(handler)
            handler.close()


def delete_after_exit(path):
    """Delete a file once this program has exited (Windows locks a running .exe)."""
    literal = str(path).replace("'", "''")
    script = (f"$p = '{literal}'; for ($i = 0; $i -lt 60; $i++) {{ Start-Sleep -Milliseconds 500; "
              "Remove-Item -LiteralPath $p -Force -ErrorAction SilentlyContinue; "
              "if (-not (Test-Path -LiteralPath $p)) { break } }")
    subprocess.Popen(
        ["powershell.exe", "-NoLogo", "-NoProfile", "-NonInteractive",
         "-WindowStyle", "Hidden", "-Command", script],
        close_fds=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)


def remove_installed_exe():
    """Remove the installed program. Returns a note when it happens later."""
    STARTUP_LINK.unlink(missing_ok=True)
    LEGACY_EXE.unlink(missing_ok=True)
    if not INSTALLED_EXE.exists():
        return None
    if is_installed_copy():
        delete_after_exit(INSTALLED_EXE)
        return "When this window closes"
    try:
        INSTALLED_EXE.unlink()
    except OSError as e:
        raise InstallError("Could not remove TFR", str(e)) from e
    return None
