"""TFR - Tools for Raz.

A small Windows tray utility: shows RAM usage inside the tray icon. A left click
opens a small panel (flyout.py) with a few shortcuts; a right click opens the
same shortcuts as a plain menu. In the background it can turn Bluetooth off
when nothing is connected (bluetooth.py).

The downloaded wizard installs TFR.exe for the current user.
"""

import copy
import tempfile
import time
import json
import logging
import os
import sys
import threading
import tkinter as tk
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pystray
from tray import BLACK, WHITE, TrayIcon, read_memory

import app_identity
import bluetooth
import display_scale
import flyout
import installer
import wmc
from flyout import Row


__version__ = "1.8.0"

log = logging.getLogger("TFR")


# =========================
# Settings
# =========================

DATA_DIR = Path(os.environ.get("APPDATA") or Path.home()) / "TFR"
CONFIG_PATH = DATA_DIR / "config.json"
LOG_PATH = DATA_DIR / "TFR.log"

# Features that can be shown or hidden in the flyout and the right-click menu
FEATURES = ("text_color", "display_scale", "optimize_memory", "rotate_pdf", "glidex",
            "utorrent")
HIDDEN_BY_DEFAULT = ("text_color", "utorrent")  # Ticked in the settings when wanted
# What setup can include. The rest is left out of the flyout's settings as well.
SETUP_CHOICES = FEATURES + ("bluetooth_auto_off",)

DEFAULT_CONFIG = {
    "refresh_interval_seconds": 0.5,
    "display": "",                  # Display Scale changes this display (setup picks it; "" = main)
    "display_scales": [175, 225],   #   switching between these two scales
    "follow_system": True,      # Colors from the Windows mode (dark: white text, black panel)
    "text_color": "white",      # Otherwise: number in the tray icon, "white" or "black"
    "panel_color": "black",     #   and the flyout, "black" or "white"
    # SETUP_CHOICES that setup included. None (no config.json yet): all
    "included": None,
    "features": {feature: feature not in HIDDEN_BY_DEFAULT for feature in FEATURES},
    "bluetooth_auto_off": True,     # Turn Bluetooth off when nothing is connected
    "bluetooth_idle_timeout": 30,   #   for this many minutes (bluetooth.TIMEOUT_OPTIONS)
    # Programs the shortcuts start (setup finds them; %VARIABLES% are allowed)
    "wmc_path": wmc.DEFAULT_PATH,
    "utorrent_path": r"%APPDATA%\uTorrent\uTorrent.exe",
}

# TFR's identity in Windows. With the Start menu shortcut APP_NAME.lnk, Windows
# shows APP_NAME and the TFR logo at the top of TFR's notifications (see
# app_identity.py). Without it, Windows shows an old snapshot of the tray icon.
APP_ID = app_identity.APP_ID
APP_NAME = "TFR"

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
    "display": lambda v: isinstance(v, str),
    "display_scales": lambda v: (
        isinstance(v, list)
        and len(v) == 2
        and all(_is_int(scale) and scale in display_scale.SCALES for scale in v)
    ),
    "follow_system": lambda v: isinstance(v, bool),
    "text_color": lambda v: v in ("white", "black"),
    "panel_color": lambda v: v in ("white", "black"),
    "included": lambda v: v is None or (
        isinstance(v, list)
        and all(choice in SETUP_CHOICES for choice in v)
        and len(set(v)) == len(v)
    ),
    "features": lambda v: isinstance(v, dict),
    "bluetooth_auto_off": lambda v: isinstance(v, bool),
    "bluetooth_idle_timeout": lambda v: _is_int(v) and v in bluetooth.TIMEOUT_OPTIONS,
    "wmc_path": lambda v: isinstance(v, str) and v != "",
    "utorrent_path": lambda v: isinstance(v, str) and v != "",
}

# Keys of older versions, dropped without a warning
OLD_CONFIG_KEYS = ("display_id",)   # Replaced by "display", which setup picks

_config_lock = threading.Lock()


def _decode(raw: bytes) -> dict:
    data = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Settings must be a JSON object")
    return data


def _backup(path: Path) -> Path:
    return path.with_name(path.name + ".bak")


def load_config(path: Path, create=True) -> dict:
    config = copy.deepcopy(DEFAULT_CONFIG)
    for source in (path, _backup(path)):
        try:
            data = _decode(source.read_bytes())
        except FileNotFoundError:
            continue
        except (OSError, ValueError, RecursionError) as error:
            log.warning("Cannot read %s: %s", source, error)
            continue
        if source != path:
            log.warning("Using previous settings from %s", source)
        break
    else:
        if create and not path.exists():
            save_config(config, path)
        return config

    for key, value in data.items():
        if key in OLD_CONFIG_KEYS:
            continue
        check = CONFIG_CHECKS.get(key)
        if check is not None and not check(value):
            log.warning("Invalid setting %s, using default", key)
        elif key == "features":
            for feature, shown in value.items():
                if feature not in FEATURES or isinstance(shown, bool):
                    config[key][feature] = shown
                else:
                    log.warning("Ignoring invalid visibility for %s", feature)
        else:
            # Round-trip newer keys without applying unknown settings.
            config[key] = value

    # Settings from before "included" existed: what they show counts as included
    # (saved with the next change)
    if config["included"] is None:
        shown = data.get("features")
        if not isinstance(shown, dict) or "rotate_pdf" not in shown:
            config["features"]["rotate_pdf"] = False    # Needs PdfCraft, which setup installs
        config["included"] = [feature for feature in FEATURES if config["features"][feature]]
        if config["bluetooth_auto_off"]:
            config["included"].append("bluetooth_auto_off")

    # What setup left out stays off: its program may not be on this computer
    included = config["included"]
    for feature in FEATURES:
        if feature not in included:
            config["features"][feature] = False
    if "bluetooth_auto_off" not in included:
        config["bluetooth_auto_off"] = False
    return config


def _replace(path: Path, data: bytes) -> None:
    # A same-directory rename keeps readers from seeing partial JSON.
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def write_config(config, path):
    """Save atomically, keeping the last readable settings for recovery."""
    with _config_lock:
        payload = (json.dumps(config, indent=4) + "\n").encode("utf-8")
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            previous = path.read_bytes()
            _decode(previous)
        except (FileNotFoundError, ValueError, RecursionError):
            pass
        else:
            if previous == payload:
                return
            _replace(_backup(path), previous)
        _replace(path, payload)


def save_config(config, path):
    try:
        write_config(config, path)
        return True
    except (OSError, TypeError, ValueError, RecursionError) as error:
        log.error("Could not save %s: %s", path, error)
        return False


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

def is_already_running():
    """Return True if another TFR is already running in this Windows session."""
    return not installer.claim(installer.INSTANCE_MUTEX)


# =========================
# RAM monitor
# =========================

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


def pages_text(pages):
    """E.g. "5 pages · 3 landscape, 2 portrait"."""
    kinds = [f"{count} {kind}" for count, kind in (
        (pages.landscape, "landscape"), (pages.portrait, "portrait")) if count]
    if len(kinds) == 1 and pages.total in (pages.landscape, pages.portrait):
        kinds = [kinds[0].split()[1]]
    total = f"{pages.total} {'page' if pages.total == 1 else 'pages'}"
    return " · ".join([total, *([", ".join(kinds)] if kinds else [])])


# =========================
# Tray app
# =========================

class TrayApp:
    """The UI and tray have separate message loops:

    - main thread: the tkinter loop, which draws the flyout
    - "tray": RAM timer, icon and right-click menu (pystray)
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
        self._scale_lock = threading.Lock()
        self._optimize_lock = threading.Lock()
        self._pdf_lock = threading.Lock()
        self._rotate_dialog = None
        self._ui_running = False
        self._features = self._define_features()

    @property
    def stopping(self) -> bool:
        return self._stop.is_set()

    def _build_menu(self):
        items = [pystray.MenuItem("Open TFR", self._on_left_click, default=True, visible=False)]
        for row, commands in self._features:
            def visible(item, key=row.key):
                return self.config["features"].get(key, True)
            for label, action in commands:
                items.append(pystray.MenuItem(label, action, visible=visible))
        items.append(pystray.MenuItem("Exit", self.exit_program))
        return pystray.Menu(*items)

    def _define_features(self):
        """Keep a shortcut's row, menu actions and shared visibility key together."""
        def feature(key, glyph, label, menu, action, *, extra=(), **options):
            row = Row(chr(glyph), label, lambda: action(None, None), key=key, **options)
            return row, ((menu, action), *extra)

        return (
            feature("text_color", 0xE790, "Text color", "Toggle Text Color",
                    self.toggle_text_color, value=lambda: "White" if self.text_color == WHITE else "Black"),
            feature("display_scale", 0xE7F4, "Display scale", "Toggle Display Scale",
                    self.toggle_display_scale, value=self._display_scale_text),
            feature("optimize_memory", 0xEA99, "Optimize memory", "Optimize Memory",
                    self.optimize_memory, extra=(("Open WMC", self.open_win_memory_cleaner),)),
            feature("rotate_pdf", 0xE7AD, "Rotate PDF", "Rotate PDF", self.rotate_pdf),
            feature("glidex", 0xEBC6, "GlideX", "Open GlideX", self.open_glidex),
            feature("utorrent", 0xE896, "uTorrent", "Open uTorrent", self.open_utorrent,
                    button=(chr(0xE8B7), self.open_utorrent_folder)),
        )

    def _flyout_rows(self):
        return [row for row, commands in self._features]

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
            if self.icon is not None:
                self.icon.refresh()
        elif name == "features" and self.icon is not None:
            self.icon.request_menu()  # Show or hide items in the right-click menu
        elif name in ("bluetooth_auto_off", "bluetooth_idle_timeout"):
            self.call_in_ui(self._apply_bluetooth_settings)

        if self.config_path is not None and not save_config(self.config, self.config_path):
            self.notify("Settings changed for this session only. Could not save config.json.")

    def _apply_bluetooth_settings(self):
        self.bluetooth.configure(self.config["bluetooth_auto_off"],
                                 self.config["bluetooth_idle_timeout"])

    def run(self):
        self.root = tk.Tk()
        self.root.report_callback_exception = sys.excepthook
        self.root.withdraw()  # Only the flyout is ever shown
        self.flyout = flyout.Flyout(
            self.root, self._flyout_rows(), read_memory,
            self.get_setting, self.set_setting, self.quit,
            on_setup=lambda: installer.start_tfr("--setup"),
            on_uninstall=lambda: installer.start_tfr("--uninstall"),
            icon_rect=self.tray_icon_rect)

        # Started from inside the UI loop, which Windows' replies are handed to
        self.bluetooth = bluetooth.AutoOff(self.root, self.call_in_ui)
        self.root.after(0, self._apply_bluetooth_settings)

        tray_thread = threading.Thread(target=self._run_tray, name="tray", daemon=True)
        self._ui_running = True
        tray_thread.start()
        installer.listen_for_exit(self.quit)
        installer.listen_for_open(lambda: self.call_in_ui(self.flyout.show))
        try:
            self.root.mainloop()
        finally:
            self._ui_running = False
            self._stop.set()
            if self.icon is not None:
                try:
                    self.icon.stop()
                except Exception:
                    log.exception("Could not remove the tray icon")
            self.flyout.hide(animate=False)
            if self._rotate_dialog is not None:
                self._rotate_dialog.close()
            self.bluetooth.close()
            tray_thread.join(timeout=3)  # Let the tray icon remove itself
            self.root.destroy()

    def _run_tray(self):
        try:
            self.icon = TrayIcon(self)
            if not self.stopping:
                self.icon.run()
        except Exception:
            log.exception("The tray icon stopped with an error")
        finally:
            # Without a tray icon there is no way to use TFR, so stop everything
            self._stop.set()
            self.call_in_ui(self._quit_ui)

    def call_in_ui(self, func):
        """Run func on the main (tkinter) thread."""
        if not self._ui_running or (self._stop.is_set() and func != self._quit_ui):
            return
        try:
            # tkinter passes calls from other threads to its own thread
            def dispatch():
                if self._ui_running and (not self._stop.is_set() or func == self._quit_ui):
                    func()
            self.root.after(0, dispatch)
        except (RuntimeError, tk.TclError):
            pass  # The UI loop just stopped

    def _on_left_click(self, icon, _item):
        clicked = time.monotonic()
        point = flyout.cursor_position()
        self.call_in_ui(lambda: self.flyout.toggle(clicked, point))

    def environment_changed(self):
        # Changes a revision counter only. No Tk calls on the tray thread.
        if not self._stop.is_set():
            self.flyout.environment_changed()

    def dismiss_panel(self):
        self.call_in_ui(lambda: self.flyout.hide(animate=False))

    def tray_icon_rect(self):
        """Where the tray icon is on the screen, or None.

        pystray keeps the icon's window in _hwnd, and adds the icon as number 0.
        """
        hwnd = getattr(self.icon, "_hwnd", None)
        return flyout.notify_icon_rect(hwnd) if hwnd else None

    def quit(self):
        if self._stop.is_set():
            return
        log.info("Exiting")
        self._stop.set()
        self.call_in_ui(self._quit_ui)

    def _quit_ui(self):
        self.root.quit()  # Makes mainloop() in run() return

    # ---------- Errors ----------

    def notify(self, message, title="TFR"):
        """Show a Windows notification from the tray icon.

        Windows shows the title in bold under its own header line, which shows
        the TFR logo and APP_NAME for every notification.
        """
        if self.icon is None or self._stop.is_set():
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

    # ---------- Menu: toggle text color ----------

    def toggle_text_color(self, icon, _item):
        if icon is not None:
            self.call_in_ui(lambda: self.toggle_text_color(None, None))
        else:
            self.set_setting("text_color", "black" if self.text_color == WHITE else "white")

    # ---------- Menu: toggle Windows display scale ----------

    def _start_action(self, name, lock, action):
        """Reserve the action before creating its worker, even on rapid clicks.

        Returns whether it started.
        """
        if self._stop.is_set() or not lock.acquire(blocking=False):
            return False

        def run():
            try:
                if not self._stop.is_set():
                    action()
            except Exception:
                log.exception("%s failed", name)
                self.notify(f"{name} failed. See {LOG_PATH}")
            finally:
                lock.release()

        try:
            threading.Thread(target=run, name=name, daemon=True).start()
        except RuntimeError:
            lock.release()
            log.exception("Could not start %s", name)
            self.notify(f"Could not start {name}")
            return False
        return True

    def toggle_display_scale(self, icon, _item):
        self._start_action("display-scale", self._scale_lock, self._change_display_scale)

    def _change_display_scale(self):
        # From the first scale to the second, and from any other back to the first
        try:
            display, before, after = display_scale.toggle(
                self.config["display"], self.config["display_scales"])
        except display_scale.DisplayScaleError as e:
            self.report_error(str(e), e.details)
            return
        if not self.stopping:
            self.icon.refresh()
        log.info("Display scale changed on %s: %d%% -> %d%%", display.name, before, after)

    def _display_scale_text(self):
        """The chosen display's scale now, for the flyout row."""
        percent = display_scale.current_percent(self.config["display"])
        return "" if percent is None else f"{percent}%"

    # ---------- Menu: optimize memory with WinMemoryCleaner ----------

    def optimize_memory(self, icon, _item):
        self._start_action("optimize-memory", self._optimize_lock, self._run_optimization)

    def _run_optimization(self):
        try:
            result = wmc.optimize(os.path.expandvars(self.config["wmc_path"]))
        except wmc.SetupCancelled:
            log.info("WinMemoryCleaner task setup cancelled at the UAC prompt")
        except wmc.WmcError as e:
            self.report_error(str(e), e.details)
        except Exception:
            log.exception("Memory optimization failed")
            self.notify(f"Memory optimization failed\nDetails in {LOG_PATH}")
        else:
            if self.stopping:
                return
            self.icon.refresh()
            self.notify(optimization_message(result), title="Windows Memory Cleaner")

    # ---------- Menu: rotate the PDF selected in File Explorer ----------

    def rotate_pdf(self, icon, _item):
        self._start_action("rotate-pdf", self._pdf_lock, self._ask_rotation)

    def _ask_rotation(self):
        """Find the selected PDFs and count their pages, then open the question."""
        import explorer
        import pdf_rotate

        paths = explorer.selected_files(".pdf")
        if not paths:
            self.notify("Select a PDF in File Explorer first", title="Rotate PDF")
            return
        try:
            pages = sum(map(pdf_rotate.count_pages, paths), pdf_rotate.Pages())
        except pdf_rotate.PdfError as e:
            self.report_error(str(e), e.details)
            return
        self.call_in_ui(lambda: self._show_rotate_dialog(paths, pages))

    def _show_rotate_dialog(self, paths, pages):
        import rotate_dialog

        if self._rotate_dialog is not None:
            self._rotate_dialog.close()
        name = os.path.basename(paths[0]) if len(paths) == 1 else f"{len(paths)} PDF files"
        dialog = self._rotate_dialog = rotate_dialog.RotateDialog(
            self.root, flyout.theme_for(self.get_setting("panel_color")), name,
            pages_text(pages), pages.suggested,
            lambda wanted: self._start_action(
                "rotate-pdf", self._pdf_lock, lambda: self._rotate(paths, wanted, dialog)))

    def _rotate(self, paths, wanted, dialog):
        """Turn the pages, then tell the dialog how it went."""
        import pdf_rotate

        turned = 0
        failed = []
        for path in paths:
            try:
                count = pdf_rotate.rotate(path, wanted)
            except pdf_rotate.PdfError as e:
                log.error("%s\n%s", e, e.details)
                failed.append(str(e))
            except Exception:   # The dialog waits for an answer in any case
                log.exception("Rotating %s failed", path)
                failed.append(f"Could not rotate {os.path.basename(path)}")
            else:
                turned += count
                log.info("Rotated %d pages to %s in %s", count, wanted, path)

        if failed:
            more = f" (and {len(failed) - 1} more)" if len(failed) > 1 else ""
            text = failed[0] + more
        elif turned:
            text = f"{turned} {'page' if turned == 1 else 'pages'} turned to {wanted}"
        else:
            text = f"All pages are already {wanted}"

        def show():
            if dialog.is_open:
                dialog.finish(not failed, text)
            elif failed:    # Closed meanwhile: a failure is still never silent
                self.notify(text, title="Rotate PDF")

        self.call_in_ui(show)

    # ---------- Menu: open WinMemoryCleaner ----------

    def open_win_memory_cleaner(self, icon, _item):
        app_path = os.path.expandvars(self.config["wmc_path"])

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
        app_path = os.path.expandvars(self.config["utorrent_path"])

        try:
            # If uTorrent is already running, this brings its window up
            os.startfile(app_path)
            log.info("Started uTorrent")
        except OSError as e:
            self.report_error("Could not open uTorrent", f"{app_path}: {e}")

    def open_utorrent_folder(self):
        folder = os.path.dirname(os.path.expandvars(self.config["utorrent_path"]))

        try:
            os.startfile(folder)  # Opens it in File Explorer
            log.info("Opened %s", folder)
        except OSError as e:
            self.report_error("Could not open the uTorrent folder", f"{folder}: {e}")

    # ---------- Menu: exit ----------

    def exit_program(self, icon, _item):
        self.quit()


# =========================
# Start
# =========================

def start_mode(args):
    """"setup" or "uninstall" (the setup window), or "run" (the tray app)."""
    if "--uninstall" in args:
        return "uninstall"
    if "--setup" in args:
        return "setup"
    # A TFR.exe outside the installation directory is a download (or a newer version) to install
    if installer.is_frozen() and not installer.is_installed_copy():
        return "setup"
    return "run"


def run_setup(mode):
    if not installer.claim(installer.SETUP_MUTEX):
        log.info("Setup is already open, this copy brings it to the front and exits")
        installer.focus_setup_window()
        return

    log.info("TFR %s %s", __version__, mode)
    has_config = CONFIG_PATH.exists() or _backup(CONFIG_PATH).exists()
    config = load_config(CONFIG_PATH, create=False)
    import wizard
    wizard.Wizard(mode, config, has_config, lambda c: write_config(c, CONFIG_PATH),
                  DATA_DIR, __version__).run()


def main():
    setup_logging(LOG_PATH)
    flyout.enable_dpi_awareness()

    mode = start_mode(sys.argv[1:])
    if mode != "run":
        run_setup(mode)
        return

    if is_already_running():
        log.info("TFR is already running, this copy exits")
        return

    log.info("TFR %s starting", __version__)
    set_app_identity()

    config = load_config(CONFIG_PATH)
    TrayApp(config, CONFIG_PATH).run()

    log.info("TFR stopped")


if __name__ == "__main__":
    main()
