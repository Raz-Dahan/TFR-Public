"""TFR - Tools for Raz.

A small Windows tray utility: shows RAM usage inside the tray icon. A left click
opens a small panel (flyout.py) with a few shortcuts; a right click opens the
same shortcuts as a plain menu. In the background it can turn Bluetooth off
when nothing is connected (bluetooth.py).
"""

import copy
import ctypes
import functools
import json
import logging
import os
import subprocess
import sys
import threading
import tkinter as tk
from ctypes import wintypes
from logging.handlers import RotatingFileHandler
from pathlib import Path

import psutil
import pystray
from PIL import Image, ImageDraw, ImageFont

import app_identity
import bluetooth
import flyout
import wmc
from flyout import Row


__version__ = "1.5.0"

log = logging.getLogger("TFR")


# =========================
# Settings
# =========================

WHITE = (255, 255, 255)
BLACK = (0, 0, 0)

ICON_SIZE = 100
FONT_FILE = "segoeui.ttf"

# Settings and log live in %APPDATA%\TFR, not next to TFR.exe:
# TFR.exe usually sits in the Startup folder, and Windows opens every file there at login.
DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "TFR"
CONFIG_PATH = DATA_DIR / "config.json"
LOG_PATH = DATA_DIR / "TFR.log"

# Features that can be shown or hidden in the flyout and the right-click menu
FEATURES = ("text_color", "display_scale", "optimize_memory", "glidex", "utorrent")
HIDDEN_BY_DEFAULT = ("text_color", "utorrent")  # Ticked in the settings when wanted

UTORRENT_PATH = r"%APPDATA%\uTorrent\uTorrent.exe"

DEFAULT_CONFIG = {
    "refresh_interval_seconds": 0.5,
    "display_id": 1,
    "display_scales": [175, 225],
    "follow_system": True,      # Colors from the Windows mode (dark: white text, black panel)
    "text_color": "white",      # Otherwise: number in the tray icon, "white" or "black"
    "panel_color": "black",     #   and the flyout, "black" or "white"
    "features": {feature: feature not in HIDDEN_BY_DEFAULT for feature in FEATURES},
    "bluetooth_auto_off": True,     # Turn Bluetooth off when nothing is connected
    "bluetooth_idle_timeout": 30,   #   for this many minutes (bluetooth.TIMEOUT_OPTIONS)
}

# TFR's identity in Windows. With the Start menu shortcut APP_NAME.lnk, Windows
# shows APP_NAME and the TFR logo at the top of TFR's notifications (see
# app_identity.py). Without it, Windows shows an old snapshot of the tray icon.
APP_ID = "RazDahan.TFR"
APP_NAME = "TFR"

ERROR_ALREADY_EXISTS = 183
ERROR_CANCELLED = 1223  # The user clicked "No" on the UAC prompt


# =========================
# Config file
# =========================

def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


CONFIG_CHECKS = {
    "refresh_interval_seconds": lambda v: _is_number(v) and 0.1 <= v <= 60,
    "display_id": lambda v: _is_int(v) and v >= 1,
    "display_scales": lambda v: (
        isinstance(v, list)
        and len(v) == 2
        and all(_is_int(scale) and 100 <= scale <= 500 for scale in v)
    ),
    "follow_system": lambda v: isinstance(v, bool),
    "text_color": lambda v: v in ("white", "black"),
    "panel_color": lambda v: v in ("white", "black"),
    "features": lambda v: (
        isinstance(v, dict)
        and all(key in FEATURES and isinstance(shown, bool) for key, shown in v.items())
    ),
    "bluetooth_auto_off": lambda v: isinstance(v, bool),
    "bluetooth_idle_timeout": lambda v: _is_int(v) and v in bluetooth.TIMEOUT_OPTIONS,
}

_config_lock = threading.Lock()


def load_config(path):
    """Read config.json, falling back to defaults for anything missing or invalid.

    If the file does not exist yet, it is created with the default values.
    """
    config = copy.deepcopy(DEFAULT_CONFIG)

    if not path.exists():
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(DEFAULT_CONFIG, indent=4) + "\n", encoding="utf-8")
            log.info("Created default config: %s", path)
        except OSError as e:
            log.warning("Could not create %s: %s", path, e)
        return config

    try:
        # utf-8-sig: Notepad may save the file with a BOM
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        log.error("Could not read %s, using defaults: %s", path, e)
        return config

    if not isinstance(data, dict):
        log.error("%s must contain a JSON object, using defaults", path)
        return config

    for key, value in data.items():
        check = CONFIG_CHECKS.get(key)
        if check is None:
            log.warning("Unknown config key ignored: %s", key)
        elif check(value):
            config[key] = value
        else:
            log.warning("Invalid value for %s (%r), using default %r",
                        key, value, DEFAULT_CONFIG[key])

    # Features missing from the file are shown
    config["features"] = {**DEFAULT_CONFIG["features"], **config["features"]}
    return config


def save_config(config, path):
    """Write the settings to config.json (after a change in the flyout's settings)."""
    with _config_lock:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(config, indent=4) + "\n", encoding="utf-8")
        except OSError as e:
            log.error("Could not save %s: %s", path, e)


# =========================
# Logging
# =========================

def setup_logging(log_path):
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    formatter = logging.Formatter("%(asctime)s %(levelname)-8s %(message)s")

    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        file_handler = RotatingFileHandler(
            log_path, maxBytes=256_000, backupCount=1, encoding="utf-8")
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        pass  # No log file, but keep running

    # The built .exe has no console, so sys.stderr is None there
    if sys.stderr is not None:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        root.addHandler(console_handler)

    if not root.handlers:
        root.addHandler(logging.NullHandler())

    def log_unhandled(exc_type, exc_value, exc_tb):
        log.critical("Unhandled error", exc_info=(exc_type, exc_value, exc_tb))

    def log_unhandled_in_thread(args):
        if issubclass(args.exc_type, SystemExit):
            return
        name = args.thread.name if args.thread else "?"
        log.critical("Unhandled error in thread %s", name,
                     exc_info=(args.exc_type, args.exc_value, args.exc_traceback))

    sys.excepthook = log_unhandled
    threading.excepthook = log_unhandled_in_thread


# =========================
# App identity (notification header)
# =========================

def set_app_identity():
    """Name and logo for TFR's notifications (see APP_ID). Must run before any window.

    Only for the built .exe: from source, the shortcut would start Python.
    """
    if not getattr(sys, "frozen", False):
        return
    try:
        app_identity.register(APP_ID, APP_NAME, sys.executable)
    except OSError:
        log.warning("Could not set TFR's identity for notifications", exc_info=True)


# =========================
# Single instance
# =========================

_instance_mutex = None  # Kept open for the whole run; Windows frees it on exit


def is_already_running():
    """Return True if another TFR is already running in this Windows session."""
    global _instance_mutex

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    kernel32.CreateMutexW.argtypes = (ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR)

    ctypes.set_last_error(0)
    _instance_mutex = kernel32.CreateMutexW(None, False, "Local\\TFR-Tools-for-Raz")
    return ctypes.get_last_error() == ERROR_ALREADY_EXISTS


# =========================
# RAM monitor
# =========================

def read_ram_percent():
    return round(psutil.virtual_memory().percent)


def system_colors():
    """Colors that match the Windows mode: white text on black in dark mode, and the opposite."""
    if flyout.windows_uses_light_mode():
        return {"text_color": "black", "panel_color": "white"}
    return {"text_color": "white", "panel_color": "black"}


def optimization_message(result):
    """E.g. "1.4 GB freed · 70% → 23%"."""
    message = f"{result.before_percent}% → {result.after_percent}%"
    if result.freed_gb >= 0.1:
        message = f"{result.freed_gb:.1f} GB freed · {message}"
    return message


def read_memory():
    """(percent used, GB used, GB total), as Task Manager counts them."""
    memory = psutil.virtual_memory()
    used = memory.total - memory.available
    return round(memory.percent), used / 2**30, memory.total / 2**30


# =========================
# Create tray icon image
# =========================

@functools.cache
def get_font():
    """Load the icon font once, instead of reading it from disk on every redraw."""
    font_size = int(0.75 * ICON_SIZE)

    try:
        return ImageFont.truetype(FONT_FILE, font_size)
    except OSError:
        log.warning("Font %s not found, using Pillow's built-in font", FONT_FILE)
        return ImageFont.load_default(font_size)


def create_icon(usage_percentage, color):
    image = Image.new("RGBA", (ICON_SIZE, ICON_SIZE), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    font = get_font()

    usage_text = str(usage_percentage)

    bbox = draw.textbbox((0, 0), usage_text, font=font)
    usage_width = bbox[2] - bbox[0]
    usage_height = bbox[3] - bbox[1]

    icon_center_x = ICON_SIZE / 2
    icon_center_y = ICON_SIZE / 2

    usage_x = icon_center_x - usage_width / 2
    usage_y = icon_center_y - int(usage_height / 1.05)

    draw.text(
        (usage_x, usage_y),
        usage_text,
        font=font,
        fill=color
    )

    return image


# =========================
# Tray app
# =========================

class TrayApp:
    """Three threads work together:

    - main thread: the tkinter loop, which draws the flyout
    - "tray": the tray icon and its right-click menu (pystray)
    - "icon-updater": redraws the tray icon when RAM usage changes
    tkinter may only be used from the main thread, so the other threads go
    through call_in_ui(). Bluetooth Auto-Off also lives on the main thread;
    Windows reports Bluetooth changes on its own threads, through call_in_ui().
    """

    def __init__(self, config, config_path=None):
        self.config = config
        self.config_path = config_path  # Where setting changes are saved (None: not saved)

        self.icon = None
        self.root = None
        self.flyout = None
        self.bluetooth = None

        self._stop = threading.Event()
        self._wake = threading.Event()  # Set to redraw right away
        self._icon_ready = threading.Event()
        self._scale_lock = threading.Lock()
        self._optimize_lock = threading.Lock()
        self._ui_running = False

    def _build_menu(self):
        def shown(feature):
            return lambda item: self.config["features"].get(feature, True)

        return pystray.Menu(
            # Hidden default item: pystray runs it on a left click
            pystray.MenuItem("Open TFR", self._on_left_click, default=True, visible=False),
            pystray.MenuItem("Toggle Text Color", self.toggle_text_color,
                             visible=shown("text_color")),
            pystray.MenuItem("Toggle Display Scale", self.toggle_display_scale,
                             visible=shown("display_scale")),
            pystray.MenuItem("Optimize Memory", self.optimize_memory,
                             visible=shown("optimize_memory")),
            pystray.MenuItem("Open WMC", self.open_win_memory_cleaner),
            pystray.MenuItem("Open GlideX", self.open_glidex, visible=shown("glidex")),
            pystray.MenuItem("Open uTorrent", self.open_utorrent, visible=shown("utorrent")),
            pystray.MenuItem("Exit", self.exit_program)
        )

    def _flyout_rows(self):
        return [
            Row(chr(0xE790), "Text color", lambda: self.toggle_text_color(None, None),
                value=lambda: "White" if self.text_color == WHITE else "Black",
                key="text_color"),
            Row(chr(0xE7F4), "Display scale", lambda: self.toggle_display_scale(None, None),
                value=lambda: f"{flyout.display_scale_percent()}%",
                key="display_scale"),
            Row(chr(0xEA99), "Optimize memory", lambda: self.optimize_memory(None, None),
                key="optimize_memory"),
            Row(chr(0xEBC6), "GlideX", lambda: self.open_glidex(None, None),
                key="glidex"),
            Row(chr(0xE896), "uTorrent", lambda: self.open_utorrent(None, None),
                key="utorrent"),
        ]

    # ---------- Settings (changed from the flyout) ----------

    @property
    def text_color(self):
        """Color of the number in the tray icon, as RGB."""
        return BLACK if self.get_setting("text_color") == "black" else WHITE

    def get_setting(self, name):
        """A setting, with the colors as they are now (from Windows when following it)."""
        if name in ("text_color", "panel_color") and self.config["follow_system"]:
            return system_colors()[name]
        return self.config[name]

    def set_setting(self, name, value):
        """Apply a setting changed in the flyout and save it to config.json."""
        if name in ("text_color", "panel_color") and self.config["follow_system"]:
            # Choosing a color by hand stops following Windows. The other
            # color stays as it looks now.
            self.config.update(system_colors())
            self.config["follow_system"] = False

        self.config[name] = value

        if name in ("text_color", "follow_system"):
            self._wake.set()  # Redraw the tray icon now
        elif name == "features" and self.icon is not None:
            self.icon.update_menu()  # Show or hide items in the right-click menu
        elif name in ("bluetooth_auto_off", "bluetooth_idle_timeout"):
            self.call_in_ui(self._apply_bluetooth_settings)

        if self.config_path is not None:
            save_config(self.config, self.config_path)

    def _apply_bluetooth_settings(self):
        self.bluetooth.configure(self.config["bluetooth_auto_off"],
                                 self.config["bluetooth_idle_timeout"])

    def run(self):
        self.root = tk.Tk()
        self.root.withdraw()  # Only the flyout is ever shown
        self.flyout = flyout.Flyout(
            self.root, self._flyout_rows(), read_memory,
            self.get_setting, self.set_setting, self.quit)

        # Started from inside the UI loop, which Windows' replies are handed to
        self.bluetooth = bluetooth.AutoOff(self.root, self.call_in_ui)
        self.root.after(0, self._apply_bluetooth_settings)

        tray_thread = threading.Thread(target=self._run_tray, name="tray", daemon=True)
        tray_thread.start()
        threading.Thread(target=self._update_loop, name="icon-updater", daemon=True).start()

        self._ui_running = True
        try:
            self.root.mainloop()
        finally:
            self._ui_running = False
            self.quit()
            self.bluetooth.close()
            tray_thread.join(timeout=3)  # Let the tray icon remove itself
            self.root.destroy()

    def _run_tray(self):
        try:
            self.icon = pystray.Icon(
                "RAM Display",
                create_icon(read_ram_percent(), self.text_color),
                "RAM Display",
                self._build_menu()
            )
            self._icon_ready.set()
            self.icon.run()
        except Exception:
            log.exception("The tray icon stopped with an error")
        finally:
            # Without a tray icon there is no way to use TFR, so stop everything
            self._icon_ready.set()
            self._stop.set()
            self._wake.set()
            self.call_in_ui(self._quit_ui)

    def call_in_ui(self, func):
        """Run func on the main (tkinter) thread."""
        if not self._ui_running:
            return
        try:
            # tkinter passes calls from other threads to its own thread
            self.root.after(0, func)
        except RuntimeError:
            pass  # The UI loop just stopped

    def _on_left_click(self, icon, _item):
        self.call_in_ui(self.flyout.toggle)

    def quit(self):
        if not self._stop.is_set():
            log.info("Exiting")
        self._stop.set()
        self._wake.set()

        if self.icon is not None:
            try:
                self.icon.stop()
            except Exception:
                log.exception("Could not remove the tray icon")

        self.call_in_ui(self._quit_ui)

    def _quit_ui(self):
        self.root.quit()  # Makes mainloop() in run() return

    # ---------- Errors ----------

    def notify(self, message, title="TFR"):
        """Show a Windows notification from the tray icon.

        Windows shows the title in bold under its own header line, which shows
        the TFR logo and APP_NAME for every notification.
        """
        if self.icon is None:
            return
        try:
            self.icon.notify(message[:250], title[:60])  # Windows limits: 256 and 64
        except Exception:
            log.exception("Could not show a notification")

    def report_error(self, message, details=None):
        """Log an error and show it, so failures are never silent."""
        if details:
            log.error("%s\n%s", message, details)
        else:
            log.error("%s", message)

        self.notify(f"{message}\nDetails in {LOG_PATH}")

    # ---------- Update tray icon ----------

    def _update_loop(self):
        interval = self.config["refresh_interval_seconds"]
        shown = None
        last_error = None

        self._icon_ready.wait()

        while not self._stop.is_set():
            self._wake.clear()

            try:
                state = (read_ram_percent(), self.text_color)

                # Redraw only when the number or color changed: every redraw makes
                # pystray write a temporary .ico file to disk and reload it.
                if state != shown:
                    usage, color = state
                    self.icon.icon = create_icon(usage, color)
                    self.icon.title = f"RAM Usage: {usage}%"
                    shown = state

                last_error = None

            except Exception as e:
                if repr(e) != last_error:  # Log each new error once, not every refresh
                    log.exception("Could not update the tray icon")
                    last_error = repr(e)

            self._wake.wait(interval)

    # ---------- Menu: toggle text color ----------

    def toggle_text_color(self, icon, _item):
        self.set_setting("text_color", "black" if self.text_color == WHITE else "white")

    # ---------- Menu: toggle Windows display scale ----------

    def toggle_display_scale(self, icon, _item):
        threading.Thread(
            target=self._run_display_scale_toggle,
            name="display-scale",
            daemon=True
        ).start()

    def _run_display_scale_toggle(self):
        if not self._scale_lock.acquire(blocking=False):
            log.info("Display scale change already running, ignoring click")
            return

        try:
            self._change_display_scale()
        finally:
            self._scale_lock.release()

    def _change_display_scale(self):
        display_id = self.config["display_id"]
        first_scale, second_scale = self.config["display_scales"]

        # These are validated integers (see CONFIG_CHECKS), so putting them into
        # the script is safe. From any scale other than the second, go to the first.
        ps_command = f"""
$ErrorActionPreference = 'Stop'
Import-Module DisplayConfig

$current = (Get-DisplayScale -DisplayId {display_id}).CurrentScale
$target = if ($current -eq {first_scale}) {{ {second_scale} }} else {{ {first_scale} }}

Set-DisplayScale -DisplayId {display_id} -Scale $target
Write-Output "$current% -> $target%"
"""

        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE

        try:
            result = subprocess.run(
                [
                    "powershell.exe",
                    "-NoLogo",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-WindowStyle",
                    "Hidden",
                    "-Command",
                    ps_command
                ],
                startupinfo=startupinfo,
                creationflags=subprocess.CREATE_NO_WINDOW,
                stdin=subprocess.DEVNULL,  # The .exe has no console handles to inherit
                capture_output=True,
                text=True,
                errors="replace",
                timeout=60
            )
        except subprocess.TimeoutExpired:
            self.report_error("Changing the display scale timed out")
            return
        except OSError as e:
            self.report_error("Could not start PowerShell", str(e))
            return

        if result.returncode == 0:
            log.info("Display scale changed: %s", result.stdout.strip())
        else:
            details = (result.stderr.strip() or result.stdout.strip()
                       or f"PowerShell exit code {result.returncode}")
            self.report_error(
                "Could not change the display scale. Is the DisplayConfig module installed?",
                details
            )

    # ---------- Menu: optimize memory with WinMemoryCleaner ----------

    def optimize_memory(self, icon, _item):
        threading.Thread(
            target=self._run_optimization,
            name="optimize-memory",
            daemon=True
        ).start()

    def _run_optimization(self):
        if not self._optimize_lock.acquire(blocking=False):
            log.info("Memory optimization already running, ignoring click")
            return

        try:
            result = wmc.optimize()
        except wmc.SetupCancelled:
            log.info("WinMemoryCleaner task setup cancelled at the UAC prompt")
        except wmc.WmcError as e:
            self.report_error(str(e), e.details)
        except Exception:
            log.exception("Memory optimization failed")
            self.notify(f"Memory optimization failed\nDetails in {LOG_PATH}")
        else:
            self._wake.set()  # Show the new RAM usage in the tray icon right away
            self.notify(optimization_message(result), title="Windows Memory Cleaner")
        finally:
            self._optimize_lock.release()

    # ---------- Menu: open WinMemoryCleaner ----------

    def open_win_memory_cleaner(self, icon, _item):
        app_path = wmc.WMC_PATH

        try:
            # WinMemoryCleaner needs admin rights, so Windows asks for approval (UAC)
            os.startfile(app_path, "runas")
            log.info("Started %s", app_path)
        except OSError as e:
            if getattr(e, "winerror", None) == ERROR_CANCELLED:
                log.info("WinMemoryCleaner start cancelled at the UAC prompt")
            else:
                self.report_error("Could not open WinMemoryCleaner", f"{app_path}: {e}")

    # ---------- Menu: open ASUS GlideX ----------

    def open_glidex(self, icon, _item):
        # GlideX is a Microsoft Store app, so it is started by its app ID (like the
        # Start menu does). The ID stays the same when GlideX updates.
        app_id = r"shell:AppsFolder\B9ECED6F.Glidex_qmba6cd70vzyy!App"

        try:
            os.startfile(app_id)
            log.info("Started ASUS GlideX")
        except OSError as e:
            self.report_error("Could not open ASUS GlideX", f"{app_id}: {e}")

    # ---------- Menu: open uTorrent ----------

    def open_utorrent(self, icon, _item):
        app_path = os.path.expandvars(UTORRENT_PATH)

        try:
            # If uTorrent is already running, this brings its window up
            os.startfile(app_path)
            log.info("Started uTorrent")
        except OSError as e:
            self.report_error("Could not open uTorrent", f"{app_path}: {e}")

    # ---------- Menu: exit ----------

    def exit_program(self, icon, _item):
        self.quit()


# =========================
# Start
# =========================

def main():
    setup_logging(LOG_PATH)

    if is_already_running():
        log.info("TFR is already running, this copy exits")
        return

    log.info("TFR %s starting", __version__)
    flyout.enable_dpi_awareness()
    set_app_identity()

    config = load_config(CONFIG_PATH)
    TrayApp(config, CONFIG_PATH).run()

    log.info("TFR stopped")


if __name__ == "__main__":
    main()
