"""TFR's setup window: install, change the choices, update or uninstall.

TFR opens it instead of the tray icon when started from outside its installation
directory (TFR-Wizard.exe as downloaded, or a newer version), with --setup
(Settings > Run setup again) or with --uninstall (Settings > Uninstall TFR).
Setup decides what TFR includes; the panel's settings only show or hide that. It looks
like the flyout: colors from the Windows mode, sharp at any display scale.

The pages lead to a list of steps (download, save, copy, start...). The steps
run on a worker thread, since some wait for a download or a UAC prompt, and
report back to the tkinter thread through root.after().
"""

import copy
import ctypes
import logging
import os
import sys
import threading
import tkinter as tk
import tkinter.filedialog as filedialog
import tkinter.font as tkfont
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageTk

import app_identity
import bluetooth
import display_scale
import flyout
import installer
import pdf_rotate
import wmc
from flyout import CHECK, duration_label, rounded_rect_image


log = logging.getLogger("TFR")


# Segoe Fluent Icons characters
SYNC = chr(0xE895)
CROSS = chr(0xE711)
DASH = chr(0xE738)
GLOBE = chr(0xE774)
FOLDER = chr(0xE8B7)
REFRESH = chr(0xE72C)

# Own library handle, so these declarations do not clash with pystray's
dwmapi = ctypes.WinDLL("dwmapi")
dwmapi.DwmSetWindowAttribute.argtypes = (
    wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)

DWMWA_USE_IMMERSIVE_DARK_MODE = 20
DWMWA_CAPTION_COLOR = 35
DWMWA_TEXT_COLOR = 36

ERROR_TEXT = {"dark": "#FF99A4", "light": "#C42B1C"}  # Windows 11's error red

# Features in the order setup offers them: (key, label, description)
FEATURE_ROWS = (
    ("display_scale", "Display scale", "Switch between two display scales"),
    ("optimize_memory", "Optimize memory", "Free up RAM with WinMemoryCleaner"),
    ("rotate_pdf", "Rotate PDF", "Turn the PDF selected in File Explorer, with PdfCraft"),
    ("glidex", "GlideX", "Open ASUS GlideX"),
    ("utorrent", "uTorrent", "Open uTorrent"),
    ("text_color", "Text color", "Switch the tray number between white and black"),
)


def _mix(color, other, amount):
    """color moved toward other by amount (0 to 1); both "#RRGGBB"."""
    a = [int(color[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(other[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * amount):02X}" for x, y in zip(a, b))


def _readable_on(color):
    """Black or white, whichever reads better on color (by WCAG contrast).

    The accent color is the user's own, from light pastel to dark, so text on it
    cannot be one fixed color.
    """
    def linear(channel):
        channel /= 255
        return channel / 12.92 if channel <= 0.03928 else ((channel + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(int(color[i:i + 2], 16)) for i in (1, 3, 5))
    luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return "#000000" if (luminance + 0.05) / 0.05 >= 1.05 / (luminance + 0.05) else "#FFFFFF"


def _circle_image(size, fill, outline, dot=None, line=1):
    """A radio button: a circle with an optional dot in the middle."""
    k = 4
    image = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((0, 0, size * k - 1, size * k - 1), fill=fill, outline=outline, width=line * k)
    if dot:
        r = size * k * 0.22
        c = size * k / 2
        draw.ellipse((c - r, c - r, c + r, c + r), fill=dot)
    return image.resize((size, size), Image.LANCZOS)


def _default_scales(display):
    """The recommended scale and the one below it (more room), when offered."""
    allowed = display.allowed
    index = allowed.index(display.recommended) if display.recommended in allowed else len(allowed) - 1
    if index > 0:
        return [allowed[index - 1], allowed[index]]
    return list(allowed[:2])


@dataclass
class _Hit:
    """An area of the canvas that reacts to the mouse."""
    box: tuple                          # x0, y0, x1, y1
    click: Callable[[], None]
    show: Callable[[int], None]         # Draws the mouse state: 0 normal, 1 hover, 2 pressed


@dataclass
class _Step:
    label: str
    run: Callable[[], Optional[str]]    # Returns a note shown after the label, or None
    state: str = "waiting"              # waiting, running, done or failed
    note: str = ""


class Wizard:
    # Sizes in logical pixels (at 100% display scale)
    WIDTH = 460
    HEIGHT = 600
    SIDE = 32           # Left/right margin of the content
    TOP = 28
    FOOTER = 68         # The button bar at the bottom
    ROW = 54            # A row with a label and a description
    LINE = 30           # A line of the summary or of the steps
    BOX = 18            # Checkbox and radio button
    BUTTON_HEIGHT = 32
    BUTTON_WIDTH = 96   # At least
    CHIP_HEIGHT = 30
    GAP = 8

    # Font sizes in logical pixels
    TITLE_FONT = 20
    LABEL_FONT = 14
    BODY_FONT = 13
    SMALL_FONT = 12
    ICON_FONT = 14
    CHECK_FONT = 11

    def __init__(self, mode, config, has_config, save_config, data_dir, version):
        """mode: "setup" or "uninstall".

        config: the settings now (the defaults when has_config is False).
        save_config(config) writes config.json and raises OSError on failure.
        data_dir: the folder of config.json and the log (removed by uninstall).
        """
        self.mode = mode
        self.config = copy.deepcopy(config)
        self.has_config = has_config
        self.save_config = save_config
        self.data_dir = Path(data_dir)
        self.version = version

        self.root = None
        self.page = None
        self.steps = []
        self.error = None           # (message, details) of the step that failed
        self.working = False
        self.finished_kind = None   # "install", "update", "save" or "uninstall"

        self._hits = []
        self._hovered = None
        self._pressed = None
        self._images = []
        self._primary = None        # What Enter does on this page

    # =========================
    # Start
    # =========================

    def run(self):
        root = self.root = tk.Tk()
        root.withdraw()
        root.title(installer.SETUP_TITLE)
        root.resizable(False, False)
        icon = installer.resource("logo.ico")
        if icon.exists():
            try:
                root.iconbitmap(default=str(icon))
            except tk.TclError:
                log.warning("Could not set the setup window's icon", exc_info=True)

        _cursor, _monitor, work, dpi = flyout.monitor_at_cursor()
        self.scale = dpi / 96
        self.light = flyout.windows_uses_light_mode()
        self.theme = flyout.theme_for("white" if self.light else "black")
        self.on_accent = _readable_on(self.theme.accent)   # Text and marks on the accent color
        self.error_color = ERROR_TEXT["light" if self.light else "dark"]
        self._make_fonts()

        px = self._px
        self.width, self.height = px(self.WIDTH), px(self.HEIGHT)
        self.canvas = tk.Canvas(root, width=self.width, height=self.height,
                                bg=self.theme.background, highlightthickness=0, borderwidth=0)
        self.canvas.pack()
        self.canvas.bind("<Motion>", lambda e: self._set_hover(self._hit_at(e.x, e.y)))
        self.canvas.bind("<Leave>", lambda e: self._set_hover(None))
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        root.bind("<Return>", lambda e: self._primary() if self._primary else None)
        root.bind("<Escape>", lambda e: self._close())
        root.protocol("WM_DELETE_WINDOW", self._close)

        self._detect()
        self._show(self._pages()[0])

        # Centered on the display under the mouse (the title bar is about 32 px)
        x = work.left + (work.right - work.left - self.width) // 2
        y = work.top + max((work.bottom - work.top - self.height - px(32)) // 2, 0)
        root.geometry(f"+{x}+{y}")
        root.update_idletasks()
        self._style_title_bar(int(root.wm_frame(), 16))
        root.deiconify()
        root.lift()
        root.focus_force()
        root.mainloop()

    def _make_fonts(self):
        available = set(tkfont.families(self.root))

        def pick(*families):
            return next((f for f in families if f in available), "Segoe UI")

        title = pick("Segoe UI Variable Display Semibold", "Segoe UI Semibold")
        text = pick("Segoe UI Variable Text", "Segoe UI")
        icons = pick("Segoe Fluent Icons", "Segoe MDL2 Assets")
        px = self._px

        def font(family, size, **options):
            return tkfont.Font(self.root, family=family, size=-px(size), **options)

        self.fonts = {
            "title": font(title, self.TITLE_FONT),
            "label": font(text, self.LABEL_FONT),
            "body": font(text, self.BODY_FONT),
            "small": font(text, self.SMALL_FONT),
            "link": font(text, self.SMALL_FONT, underline=True),
            "icon": font(icons, self.ICON_FONT),
            "check": font(icons, self.CHECK_FONT),
        }

    def _style_title_bar(self, hwnd):
        """A title bar in the window's own colors (Windows 11; ignored on Windows 10)."""
        def set_attribute(attribute, value):
            value = ctypes.c_int(value)
            dwmapi.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(value),
                                         ctypes.sizeof(value))

        def colorref(color):
            r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
            return r | g << 8 | b << 16

        set_attribute(DWMWA_USE_IMMERSIVE_DARK_MODE, 0 if self.light else 1)
        set_attribute(DWMWA_CAPTION_COLOR, colorref(self.theme.background))
        set_attribute(DWMWA_TEXT_COLOR, colorref(self.theme.text))

    def _detect(self):
        """What this computer has, and the starting choices."""
        config = self.config
        self.installed_copy = installer.is_installed_copy()
        self.installed_version = None
        existing = installer.existing_install()
        self.start_with_windows = installer.STARTUP_LINK.exists() or installer.LEGACY_EXE.exists()
        self.startup_warning = ""
        if not self.installed_copy and existing:
            self.installed_version = installer.file_version(existing) or "?"
        # A newer (or other) TFR.exe started while one is installed: offer a plain update
        self.offer_update = self.installed_version is not None and self.has_config

        if self.mode == "uninstall":
            try:
                self.task_exists = wmc.installed_action() is not None
            except OSError:
                self.task_exists = False
            return

        self.asus = installer.is_asus()
        self.glidex = installer.glidex_installed()
        self.bluetooth = None  # Not known until Windows answers
        bluetooth.check_radio(lambda f: self.root.after(0, f), self._on_bluetooth)

        try:
            self.displays = display_scale.displays()
        except display_scale.DisplayScaleError as e:
            log.warning("Setup could not read the displays: %s (%s)", e, e.details)
            self.displays = []

        self.wmc_path = installer.find_wmc(config["wmc_path"])
        self.wmc_download = self.wmc_path is None
        self.utorrent_path = installer.find_utorrent(config["utorrent_path"])
        self.pdfcraft = pdf_rotate.find_cli() is not None

        # Ticked: what setup included before (first install: the defaults)
        if config["included"] is None:
            self.features = dict(config["features"])
            self.auto_off = config["bluetooth_auto_off"]
        else:
            self.features = {key: key in config["included"] for key, _, _ in FEATURE_ROWS}
            self.auto_off = "bluetooth_auto_off" in config["included"]
        if not self.has_config:  # First install: offer what this computer has
            self.features["glidex"] = self.glidex
            self.features["utorrent"] = self.utorrent_path is not None
        if not (self.glidex or self.asus):
            self.features["glidex"] = False  # Its row is not shown, so it could not be unticked
        if not self.displays:
            self.features["display_scale"] = False

        chosen = self._display_by_path(config["display"])
        self.display = chosen.path if chosen else ""
        scales = config["display_scales"]
        if chosen and not all(scale in chosen.allowed for scale in scales):
            scales = _default_scales(chosen)
        elif chosen and not self.has_config:
            scales = _default_scales(chosen)
        self.scales = sorted(scales)

        log.info("Setup found: ASUS %s, GlideX %s, displays %s, WinMemoryCleaner %s, uTorrent %s, "
                 "PdfCraft %s",
                 self.asus, self.glidex, [d.name for d in self.displays],
                 self.wmc_path, self.utorrent_path, self.pdfcraft)

    def _display_by_path(self, path):
        for display in self.displays:
            if path and display.path.lower() == path.lower():
                return display
        return self.displays[0] if self.displays else None

    def _on_bluetooth(self, found):
        self.bluetooth = found
        log.info("Setup found Bluetooth: %s", found)
        if found is False and self.page == "features" and not self.working:
            self._show("features")

    # =========================
    # Pages
    # =========================

    def _pages(self):
        """The pages before the steps run, in order."""
        if self.mode == "uninstall":
            return ["uninstall"]
        pages = ["update"] if self.offer_update else []
        pages.append("features")
        if self.features.get("display_scale"):
            pages.append("scale")
        if self.features.get("optimize_memory"):
            pages.append("wmc")
        if self.features.get("utorrent"):
            pages.append("utorrent")
        pages.append("ready")
        return pages

    def _next(self):
        pages = self._pages()
        self._show(pages[pages.index(self.page) + 1])

    def _back(self):
        pages = self._pages()
        self._show(pages[pages.index(self.page) - 1])

    def _step_caption(self):
        pages = [p for p in self._pages() if p != "update"]
        return f"Step {pages.index(self.page) + 1} of {len(pages)}"

    def _show(self, page):
        """Draw a page, replacing what was there."""
        self.page = page
        self.canvas.delete("all")
        self._hits = []
        self._hovered = None
        self._pressed = None
        self._images = []
        self._primary = None
        self._row_images = {}

        getattr(self, f"_draw_{page}")()
        self._hover_under_pointer()

    def _draw_update(self):
        if self.installed_version != "?":
            text = (f"TFR {self.installed_version} is installed. This replaces it "
                    f"with TFR {self.version} and keeps your settings.")
        else:
            text = f"TFR is installed. This replaces it with TFR {self.version} and keeps your settings."
        y = self._header("Update TFR", text)
        self._startup_choice(y)
        self._footer(("Update", lambda: self._start_steps("update", save=False)),
                     ("Change settings", self._next))

    def _draw_features(self):
        y = self._header("Choose TFR's features",
                         "Only these will be in TFR's panel and settings. To add "
                         "more later, run setup again from its settings.",
                         self._step_caption())

        for key, label, description in FEATURE_ROWS:
            link = None
            enabled = True
            if key == "glidex":
                if not (self.glidex or self.asus):
                    continue  # GlideX is for ASUS computers
                if not self.glidex:
                    description, link = "Not installed yet.", ("Get it", installer.GLIDEX_STORE)
            elif key == "rotate_pdf" and not self.pdfcraft:
                description = f"Installs PdfCraft, a free program ({installer.PDFCRAFT_SIZE})"
            elif key == "display_scale" and not self.displays:
                description, enabled = "Windows did not report a display", False

            y = self._check_row(y, label, description, self.features.get(key, False),
                                lambda key=key: self._toggle_feature(key), enabled, link)

        if self.bluetooth is not False:
            description = (f"Turn Bluetooth off when nothing has been connected "
                           f"for {duration_label(self.config['bluetooth_idle_timeout'])}")
            y = self._check_row(y, "Bluetooth Auto-Off", description, self.auto_off,
                                self._toggle_auto_off)

        self._footer(("Next", self._next), ("Back", self._back) if self.offer_update else None)

    def _draw_scale(self):
        px, theme = self._px, self.theme
        side = px(self.SIDE)
        y = self._header("Display scale", "The Display scale button switches between "
                                          "two scales. Pick two.", self._step_caption())
        display = self._display_by_path(self.display)

        if len(self.displays) > 1:
            y = self._caption(y, "Display")
            y = self._chips(y, [(d.path, d.name) for d in self.displays], [display.path],
                            self._choose_display) + px(14)

        y = self._caption(y, f"Now {display.current}%  ·  Recommended {display.recommended}%")
        if len(display.allowed) < 2:
            self._text(side, y, f"{display.name} offers only {display.allowed[0]}%, "
                       "so there is nothing to switch.", "body", theme.secondary,
                       width=self.width - 2 * side)
            self._footer(("Next", self._next), ("Back", self._back))
            return

        self._chips(y, [(s, f"{s}%") for s in display.allowed], self.scales, self._choose_scale)
        self._footer(("Next", self._next, len(self.scales) == 2), ("Back", self._back))

    def _draw_wmc(self):
        px = self._px
        y = self._header("WinMemoryCleaner",
                         "Optimize memory runs WinMemoryCleaner, a free program by "
                         "Igor Mundstein. It is not part of TFR.",
                         self._step_caption())

        y = self._radio_row(y, "Download the latest version",
                            "From its GitHub page, checked after the download",
                            self.wmc_download, self._choose_wmc_download)

        if self.wmc_path:
            description = self._fit(self.wmc_path, "small", self.width - px(2 * self.SIDE + 32))
        else:
            description = "Choose WinMemoryCleaner.exe"
        y = self._radio_row(y, "Use the one on this computer", description,
                            not self.wmc_download, self._choose_wmc_file)
        if self.wmc_path:
            self._action_row(y + px(8), FOLDER, "Choose another file…", self._browse_wmc)

        self._note("The first Optimize memory asks Windows for admin approval, once.")
        self._footer(("Next", self._next, self.wmc_download or bool(self.wmc_path)),
                     ("Back", self._back))

    def _draw_utorrent(self):
        px, theme = self._px, self.theme
        side = px(self.SIDE)

        if self.utorrent_path:
            y = self._header("uTorrent", "TFR opens this uTorrent:", self._step_caption())
            item = self._text(side, y, self._fit(self.utorrent_path, "body", self.width - 2 * side),
                              "body")
            self._action_row(self._bottom(item) + px(12), FOLDER, "Choose another file…",
                             self._browse_utorrent)
        else:
            y = self._header("uTorrent", "uTorrent was not found on this computer. Its "
                                         "installer offers extra programs to decline, so TFR "
                                         "leaves installing it to you.",
                             self._step_caption())
            y = self._action_row(y, GLOBE, "Open uTorrent's download page",
                                 lambda: self._open(installer.UTORRENT_PAGE))
            y = self._action_row(y, FOLDER, "Choose uTorrent.exe…", self._browse_utorrent)
            self._action_row(y, REFRESH, "Look again", self._find_utorrent)
            self._note("Without it, uTorrent is left out of the panel. Run setup again "
                       "from TFR's settings once it is installed.")

        self._footer(("Next", self._next), ("Back", self._back))

    def _startup_choice(self, y):
        if installer.is_frozen():
            def toggle():
                self.start_with_windows = not self.start_with_windows
                self._show(self.page)
            self._check_row(y, "Start TFR when I sign in",
                            "Add a shortcut to my Windows Startup folder.",
                            self.start_with_windows, toggle)

    def _draw_ready(self):
        kind = self._setup_kind()
        title = {"install": "Ready to install", "update": "Ready to update",
                 "save": "Ready to save"}[kind]
        y = self._header(title, None, self._step_caption())

        for line in self._summary():
            y = self._summary_line(y, line)

        self._startup_choice(y)
        label = {"install": "Install", "update": "Update", "save": "Save"}[kind]
        self._footer((label, lambda: self._start_steps(kind)), ("Back", self._back))

    def _draw_uninstall(self):
        px = self._px
        y = self._header("Uninstall TFR", "This removes from this computer:")
        lines = ["TFR and its Startup shortcut", "Its settings and log",
                 "Its Start menu shortcut"]
        if self.task_exists:
            lines.append("The WinMemoryCleaner task (Windows asks for approval)")
        if installer.LOCAL_DIR.exists():
            lines.append("WinMemoryCleaner, if setup downloaded it")
        for line in lines:
            y = self._summary_line(y, line, glyph=DASH)

        self._note("Other programs, like uTorrent and PdfCraft, stay. Remove them in Windows Settings.")
        self._footer(("Uninstall", lambda: self._start_steps("uninstall")),
                     ("Cancel", self._close))

    def _draw_work(self):
        px, theme = self._px, self.theme
        side = px(self.SIDE)
        titles = {"install": "Installing TFR", "update": "Updating TFR",
                  "save": "Saving your choices", "uninstall": "Uninstalling TFR"}
        title = "Something went wrong" if self.error else titles[self.finished_kind]
        y = self._header(title)

        for step in self.steps:
            glyph, color = {
                "waiting": ("•", theme.disabled),
                "running": (SYNC, theme.accent),
                "done": (CHECK, theme.accent),
                "failed": (CROSS, self.error_color),
            }[step.state]
            middle = y + px(self.LINE) // 2
            font = "label" if glyph == "•" else "icon"
            self.canvas.create_text(side + px(8), middle, text=glyph, font=self.fonts[font],
                                    fill=color)
            label_color = theme.disabled if step.state == "waiting" else theme.text
            item = self._text(side + px(28), middle, step.label, "body", label_color, anchor="w")
            if step.note:
                x = self.canvas.bbox(item)[2] + px(8)
                self._text(x, middle, step.note, "small", theme.secondary, anchor="w")
            y += px(self.LINE)

        if self.error:
            message, details = self.error
            item = self._text(side, y + px(16), message, "body", self.error_color,
                              width=self.width - 2 * side)
            if details:
                self._text(side, self._bottom(item) + px(6), details, "small", theme.secondary,
                           width=self.width - 2 * side)
            self._footer(("Try again", self._retry), ("Close", self._close))

    def _draw_done(self):
        side = self._px(self.SIDE)
        kind = self.finished_kind
        if kind == "uninstall":
            notes = [s.note for s in self.steps if s.note]
            text = "TFR was removed from this computer."
            if any("declined" in note for note in notes):
                text += (" The WinMemoryCleaner task was kept. To remove it, run in an admin "
                         f'PowerShell:  schtasks /Delete /TN "{wmc.TASK_NAME}" /F')
            self._header("TFR is uninstalled", text)
            self._footer(("Close", self._close))
            return

        if self.startup_warning:
            self._header("TFR is running", self.startup_warning)
        elif kind == "save":
            self._header("Saved", "TFR started again with your choices.")
        else:
            text = ("TFR is running. Its number is next to the clock; "
                    "click it to open the panel.\n\nDon't see it? Click ^ next to the clock "
                    "and drag TFR to the taskbar.")
            if installer.is_frozen() and not self.installed_copy:
                text += (f"\n\nThe {Path(sys.executable).name} you downloaded is no longer "
                         "needed and can be deleted.")
            self._header("TFR is ready", text)
        self._footer(("Open TFR", self._open_tfr), ("Close", self._close))

    def _open_tfr(self):
        """Close setup and open the panel of the TFR it just started."""
        if not installer.open_tfr_panel():
            log.warning("Could not open TFR's panel: it does not listen")
        self.root.destroy()

    # =========================
    # Choices
    # =========================

    def _toggle_feature(self, key):
        self.features[key] = not self.features.get(key, False)
        self._show("features")

    def _toggle_auto_off(self):
        self.auto_off = not self.auto_off
        self._show("features")

    def _choose_display(self, path):
        self.display = path
        display = self._display_by_path(path)
        if not all(scale in display.allowed for scale in self.scales):
            self.scales = _default_scales(display)
        self._show("scale")

    def _choose_scale(self, scale):
        if scale in self.scales:
            self.scales.remove(scale)
        elif len(self.scales) < 2:
            self.scales.append(scale)
        else:
            self.scales = [self.scales[-1], scale]  # The older choice gives way
        self.scales.sort()
        self._show("scale")

    def _choose_wmc_download(self):
        self.wmc_download = True
        self._show("wmc")

    def _choose_wmc_file(self):
        if self.wmc_path:
            self.wmc_download = False
            self._show("wmc")
        else:
            self._browse_wmc()

    def _browse_wmc(self):
        path = self._ask_file("Choose WinMemoryCleaner.exe", "WinMemoryCleaner.exe", self.wmc_path)
        if path:
            self.wmc_path, self.wmc_download = path, False
        self._show("wmc")

    def _browse_utorrent(self):
        path = self._ask_file("Choose uTorrent.exe", "uTorrent.exe", self.utorrent_path)
        if path:
            self.utorrent_path = path
        self._show("utorrent")

    def _find_utorrent(self):
        self.utorrent_path = installer.find_utorrent()
        self._show("utorrent")

    def _ask_file(self, title, name, current):
        start = os.path.dirname(current) if current else str(Path.home() / "Downloads")
        path = filedialog.askopenfilename(
            parent=self.root, title=title, initialdir=start,
            filetypes=[(name, name), ("Programs", "*.exe")])
        return os.path.normpath(path) if path else None

    def _open(self, target):
        try:
            os.startfile(target)
        except OSError:
            log.warning("Could not open %s", target, exc_info=True)

    def _setup_kind(self):
        if self.installed_copy or not installer.is_frozen():
            return "save"
        return "update" if installer.existing_install() else "install"

    def _final_config(self):
        """config.json as chosen in setup.

        "included" is what setup ticked: only that is in the panel, the menu
        and the panel's settings. Something newly included is shown (and
        Auto-Off turned on); what was included before keeps its state from
        the panel's settings.
        """
        config = copy.deepcopy(self.config)
        chosen = dict(self.features)

        display = self._display_by_path(self.display)
        if chosen.get("display_scale") and display and len(self.scales) == 2:
            config["display"] = display.path
            config["display_scales"] = list(self.scales)
        else:
            chosen["display_scale"] = False

        if chosen.get("optimize_memory") and self.wmc_path and not self.wmc_download:
            config["wmc_path"] = self.wmc_path

        if self.utorrent_path:
            config["utorrent_path"] = self.utorrent_path
        else:
            chosen["utorrent"] = False

        included = [key for key, _, _ in FEATURE_ROWS if chosen.get(key)]
        if self.auto_off and self.bluetooth is not False:
            included.append("bluetooth_auto_off")
        before = set(self.config["included"] or ())  # None: settings from before setup

        def on(key, now):
            return key in included and (key not in before or now)

        config["included"] = included
        config["features"] = {key: on(key, self.config["features"].get(key, True))
                              for key, _, _ in FEATURE_ROWS}
        config["bluetooth_auto_off"] = on("bluetooth_auto_off", self.config["bluetooth_auto_off"])
        return config

    def _summary(self):
        included = self._final_config()["included"]
        labels = [label for key, label, _ in FEATURE_ROWS if key in included]
        lines = [f"Include: {', '.join(labels)}" if labels else "No shortcuts, only RAM usage"]

        if "display_scale" in included:
            display = self._display_by_path(self.display)
            lines.append(f"Switch {display.name} between {self.scales[0]}% and {self.scales[1]}%")
        if "optimize_memory" in included:
            if self.wmc_download:
                lines.append("Download WinMemoryCleaner")
            else:
                lines.append(f"Use {self._fit(self.wmc_path, 'body', self._px(330))}")
        if "rotate_pdf" in included and not self.pdfcraft:
            lines.append(f"Download and install PdfCraft ({installer.PDFCRAFT_SIZE})")
        if self.features.get("utorrent") and not self.utorrent_path:
            lines.append("Leave out uTorrent (not found)")
        if "bluetooth_auto_off" in included:
            minutes = self.config["bluetooth_idle_timeout"]
            lines.append(f"Turn Bluetooth off after {duration_label(minutes)} with nothing connected")
        return lines

    # =========================
    # Steps
    # =========================

    def _start_steps(self, kind, save=True):
        """kind: "install", "update", "save" or "uninstall". save=False only for a
        plain update (the Update page), which keeps the settings as they are."""
        self.finished_kind = kind
        if kind == "uninstall":
            self.steps = self._uninstall_steps()
        else:
            self.steps = self._install_steps(save=save)
        self._run_steps()

    def _install_steps(self, save):
        steps = []
        if save and self.features.get("optimize_memory") and self.wmc_download:
            steps.append(_Step("Download WinMemoryCleaner", self._download_wmc))
        if save and self.features.get("rotate_pdf") and not self.pdfcraft:
            steps.append(_Step("Download and install PdfCraft", installer.install_pdfcraft))
        if save:
            steps.append(_Step("Save your choices", self._save))
        if installer.tfr_is_running():
            steps.append(_Step("Close the TFR that runs now", installer.close_running_tfr))
        if installer.is_frozen() and not self.installed_copy:
            steps.append(_Step("Install TFR for this account", installer.install_exe))
        steps.append(_Step("Start TFR", self._start_tfr))
        if installer.is_frozen():
            steps.append(_Step("Apply sign-in preference", self._apply_startup))
        return steps

    def _uninstall_steps(self):
        steps = []
        if installer.tfr_is_running():
            steps.append(_Step("Close TFR", installer.close_running_tfr))
        if self.task_exists:
            steps.append(_Step("Remove the WinMemoryCleaner task", self._remove_task))
        steps.append(_Step("Remove the Start menu shortcut", self._remove_shortcut))
        if installer.LOCAL_DIR.exists():
            steps.append(_Step("Remove files setup downloaded",
                               lambda: installer.remove_folder(installer.LOCAL_DIR)))
        steps.append(_Step("Remove settings and log", self._remove_settings))
        steps.append(_Step("Remove TFR and its Startup shortcut", installer.remove_installed_exe))
        return steps

    def _download_wmc(self):
        self.wmc_path = installer.download_wmc()
        self.wmc_download = False  # Trying again after a later step fails does not download again

    def _save(self):
        self.save_config(self._final_config())

    def _start_tfr(self):
        installer.start_and_wait(exe=installer.INSTALLED_EXE if installer.is_frozen() else None)

    def _apply_startup(self):
        try:
            installer.configure_startup(self.start_with_windows, app_identity.APP_ID)
        except OSError:
            log.exception("Could not apply Startup preference")
            self.startup_warning = ("Windows could not update Startup. Check shell:startup "
                                    "for an older TFR.exe. You can start TFR from Start.")

    def _remove_task(self):
        try:
            wmc.remove_task()
        except wmc.SetupCancelled:
            return "Kept: approval was declined"

    def _remove_shortcut(self):
        shortcut = Path(app_identity.start_menu_folder()) / "TFR.lnk"
        shortcut.unlink(missing_ok=True)

    def _remove_settings(self):
        installer.stop_file_logging()
        installer.remove_folder(self.data_dir)

    def _run_steps(self):
        self.working = True
        self.error = None
        for step in self.steps:
            if step.state != "done":
                step.state, step.note = "waiting", ""
        self._show("work")
        threading.Thread(target=self._work, name="setup-steps", daemon=True).start()

    def _retry(self):
        self._run_steps()

    def _work(self):
        """On the worker thread: run the steps that are not done yet, in order."""
        for step in self.steps:
            if step.state == "done":
                continue
            self._post(step, "running")
            try:
                note = step.run()
            except Exception as e:
                details = getattr(e, "details", None)
                known = isinstance(e, (installer.InstallError, wmc.WmcError,
                                       display_scale.DisplayScaleError, OSError))
                log.error("Setup step failed: %s: %s%s", step.label, e,
                          f"\n{details}" if details else "", exc_info=not known)
                self._post(step, "failed", error=(str(e), details))
                return
            self._post(step, "done", note=note)
        self._post(None, "finished")

    def _post(self, step, state, note=None, error=None):
        """From the worker thread: show a step's new state."""
        def update():
            if step is not None:
                step.state, step.note = state, note or ""
            if error is not None:
                self.error = error
            if state in ("failed", "finished"):
                self.working = False
            self._show("done" if state == "finished" else "work")
        self.root.after(0, update)

    def _close(self):
        if not self.working:
            self.root.destroy()

    # =========================
    # Drawing
    # =========================

    def _px(self, value):
        return round(value * self.scale)

    def _photo(self, image):
        photo = ImageTk.PhotoImage(image, master=self.root)
        self._images.append(photo)  # tkinter drops images nothing refers to
        return photo

    def _text(self, x, y, text, font="label", color=None, anchor="nw", width=None):
        return self.canvas.create_text(x, y, text=text, font=self.fonts[font],
                                       fill=color or self.theme.text, anchor=anchor,
                                       width=width or 0)

    def _bottom(self, item):
        return self.canvas.bbox(item)[3]

    def _fit(self, text, font, width):
        """text, shortened in the middle with "…" to fit width."""
        measure = self.fonts[font].measure
        if measure(text) <= width:
            return text
        for cut in range(1, len(text)):
            middle = len(text) // 2
            shorter = text[:middle - cut // 2] + "…" + text[middle + (cut + 1) // 2:]
            if measure(shorter) <= width:
                return shorter
        return text[:1] + "…"

    def _header(self, title, text=None, caption=None):
        """Caption, title and text at the top. Returns the y below them."""
        px, theme = self._px, self.theme
        side, width = px(self.SIDE), self.width - 2 * px(self.SIDE)
        y = px(self.TOP)
        if caption:
            y = self._bottom(self._text(side, y, caption, "small", theme.secondary)) + px(4)
        y = self._bottom(self._text(side, y, title, "title")) + px(8)
        if text:
            y = self._bottom(self._text(side, y, text, "body", theme.secondary, width=width))
        return y + px(18)

    def _caption(self, y, text):
        item = self._text(self._px(self.SIDE), y, text, "small", self.theme.secondary)
        return self._bottom(item) + self._px(8)

    def _note(self, text):
        """A small note just above the buttons."""
        px = self._px
        side = px(self.SIDE)
        self._text(side, self.height - px(self.FOOTER) - px(14), text, "small",
                   self.theme.secondary, anchor="sw", width=self.width - 2 * side)

    def _row_highlight(self, height):
        """Hover and pressed backgrounds for a full-width row of this height."""
        if height not in self._row_images:
            px, theme = self._px, self.theme
            width = self.width - 2 * px(self.SIDE) + 2 * px(10)
            self._row_images[height] = tuple(
                self._photo(rounded_rect_image(width, height, px(4), color, theme.background))
                for color in (theme.hover, theme.pressed))
        return self._row_images[height]

    def _row(self, y, height, click, enabled=True):
        """A clickable full-width row with a hover background. Returns its highlight item."""
        px = self._px
        x0 = px(self.SIDE) - px(10)
        highlight = self.canvas.create_image(x0, y, anchor="nw", state="hidden")
        if enabled:
            images = self._row_highlight(height)

            def show(state):
                if state == 0:
                    self.canvas.itemconfigure(highlight, state="hidden")
                else:
                    self.canvas.itemconfigure(highlight, image=images[state - 1], state="normal")

            self._hits.append(_Hit((x0, y, self.width - x0, y + height), click, show))
        return highlight

    def _row_labels(self, x, middle, label, description, enabled, link):
        theme = self.theme
        self._text(x, middle - self._px(1), label, "label",
                   theme.text if enabled else theme.disabled, anchor="sw")
        item = self._text(x, middle + self._px(1), description, "small",
                          theme.secondary if enabled else theme.disabled)
        if link:
            text, target = link
            self._link(self.canvas.bbox(item)[2] + self._px(4), middle + self._px(1), text,
                       lambda: self._open(target))

    def _check_row(self, y, label, description, checked, click, enabled=True, link=None):
        px, theme = self._px, self.theme
        side, box = px(self.SIDE), px(self.BOX)
        height = px(self.ROW)
        middle = y + height // 2

        self._row(y, height, click, enabled)
        if checked and enabled:
            image = rounded_rect_image(box, box, px(4), theme.accent, None)
        else:
            image = rounded_rect_image(box, box, px(4), None, None,
                                       theme.secondary if enabled else theme.disabled,
                                       max(1, px(1)))
        self.canvas.create_image(side, middle, anchor="w", image=self._photo(image))
        if checked and enabled:
            self.canvas.create_text(side + box // 2, middle, text=CHECK,
                                    font=self.fonts["check"], fill=self.on_accent)
        self._row_labels(side + box + px(14), middle, label, description, enabled, link)
        return y + height

    def _radio_row(self, y, label, description, selected, click):
        px, theme = self._px, self.theme
        side, box = px(self.SIDE), px(self.BOX)
        height = px(self.ROW)
        middle = y + height // 2

        self._row(y, height, click)
        if selected:
            image = _circle_image(box, theme.accent, theme.accent, self.on_accent)
        else:
            image = _circle_image(box, None, theme.secondary, line=max(1, px(1)))
        self.canvas.create_image(side, middle, anchor="w", image=self._photo(image))
        self._row_labels(side + box + px(14), middle, label, description, True, None)
        return y + height

    def _summary_line(self, y, text, glyph=CHECK):
        px, theme = self._px, self.theme
        side = px(self.SIDE)
        middle = y + px(self.LINE) // 2
        self.canvas.create_text(side + px(8), middle, text=glyph, font=self.fonts["check"],
                                fill=theme.accent if glyph == CHECK else theme.secondary)
        self._text(side + px(28), middle, text, "body", anchor="w",
                   width=self.width - 2 * side - px(28))
        return y + px(self.LINE)

    def _link(self, x, y, text, click):
        """A link inside a line of small text: underlined, brighter on hover."""
        theme = self.theme
        item = self._text(x, y, text, "link", theme.accent)

        def show(state):
            self.canvas.itemconfigure(item, fill=theme.text if state else theme.accent)

        self._hits.append(_Hit(self.canvas.bbox(item), click, show))

    def _action_row(self, y, glyph, label, click):
        """A full-width row with an icon that does something, like opening a page."""
        px, theme = self._px, self.theme
        side = px(self.SIDE)
        height = px(self.LINE + 6)
        middle = y + height // 2
        self._row(y, height, click)
        self.canvas.create_text(side + px(8), middle, text=glyph, font=self.fonts["icon"],
                                fill=theme.text)
        self._text(side + px(28), middle, label, "body", anchor="w")
        return y + height

    def _chips(self, y, options, chosen, click):
        """Buttons in rows that wrap: [(value, label)]. Returns the y below them."""
        px, theme, canvas = self._px, self.theme, self.canvas
        side, gap, height = px(self.SIDE), px(self.GAP), px(self.CHIP_HEIGHT)
        x = side
        font = self.fonts["body"]

        for value, label in options:
            width = max(px(64), font.measure(label) + px(28))
            if x + width > self.width - side and x > side:
                x, y = side, y + height + gap

            selected = value in chosen
            if selected:
                fills = [theme.accent, _mix(theme.accent, theme.background, 0.1),
                         _mix(theme.accent, theme.background, 0.2)]
                outline, text_color = None, self.on_accent
            else:
                fills = [theme.background, theme.hover, theme.pressed]
                outline, text_color = theme.border, theme.text
            images = [self._photo(rounded_rect_image(width, height, px(4), fill, theme.background,
                                                     outline, max(1, px(1))))
                      for fill in fills]
            item = canvas.create_image(x, y, anchor="nw", image=images[0])
            canvas.create_text(x + width // 2, y + height // 2, text=label, font=font,
                               fill=text_color)

            def show(state, item=item, images=images):
                canvas.itemconfigure(item, image=images[state])

            self._hits.append(_Hit((x, y, x + width, y + height),
                                   lambda value=value: click(value), show))
            x += width + gap

        return y + height

    def _footer(self, primary, secondary=None):
        """Buttons at the bottom right. primary: (label, click[, enabled])."""
        px, theme = self._px, self.theme
        side = px(self.SIDE)
        top = self.height - px(self.FOOTER)
        self.canvas.create_line(0, top, self.width, top, fill=theme.divider)

        right = self.width - side
        label, click, *rest = primary
        enabled = rest[0] if rest else True
        right = self._button(right, top, label, click, primary=True, enabled=enabled)
        self._primary = click if enabled else None
        if secondary:
            self._button(right - px(self.GAP), top, *secondary, primary=False)

    def _button(self, right, footer_top, label, click, primary, enabled=True):
        """A button whose right edge is at `right`. Returns its left edge."""
        px, theme, canvas = self._px, self.theme, self.canvas
        font = self.fonts["body"]
        width = max(px(self.BUTTON_WIDTH), font.measure(label) + px(32))
        height = px(self.BUTTON_HEIGHT)
        x0 = right - width
        y0 = footer_top + (px(self.FOOTER) - height) // 2

        if not enabled:
            fills, outline, text_color = [theme.track], None, theme.disabled
        elif primary:
            fills = [theme.accent, _mix(theme.accent, theme.background, 0.1),
                     _mix(theme.accent, theme.background, 0.2)]
            outline, text_color = None, self.on_accent
        else:
            fills, outline, text_color = [theme.hover, theme.track, theme.pressed], theme.border, theme.text

        images = [self._photo(rounded_rect_image(width, height, px(4), fill, theme.background,
                                                 outline, max(1, px(1))))
                  for fill in fills]
        item = canvas.create_image(x0, y0, anchor="nw", image=images[0])
        canvas.create_text(x0 + width // 2, y0 + height // 2, text=label, font=font,
                           fill=text_color)
        if enabled:
            def show(state):
                canvas.itemconfigure(item, image=images[state])
            self._hits.append(_Hit((x0, y0, right, y0 + height), click, show))
        return x0

    # =========================
    # Mouse
    # =========================

    def _hit_at(self, x, y):
        for index, hit in enumerate(self._hits):
            x0, y0, x1, y1 = hit.box
            if x0 <= x < x1 and y0 <= y < y1:
                return index
        return None

    def _set_hover(self, index):
        if index == self._hovered:
            return
        if self._hovered is not None:
            self._hits[self._hovered].show(0)
        if index is not None:
            self._hits[index].show(1)
        self._hovered = index

    def _hover_under_pointer(self):
        canvas = self.canvas
        x = canvas.winfo_pointerx() - canvas.winfo_rootx()
        y = canvas.winfo_pointery() - canvas.winfo_rooty()
        self._set_hover(self._hit_at(x, y))

    def _on_press(self, event):
        self._pressed = self._hit_at(event.x, event.y)
        if self._pressed is not None:
            self._set_hover(self._pressed)
            self._hits[self._pressed].show(2)

    def _on_release(self, event):
        pressed, self._pressed = self._pressed, None
        if pressed is None:
            return
        released_on = self._hit_at(event.x, event.y)
        self._hits[pressed].show(1 if released_on == pressed else 0)
        if released_on != pressed:
            self._set_hover(released_on)
            return  # Released elsewhere: cancel, like a normal button

        try:
            self._hits[pressed].click()
        except Exception:
            log.exception("Setup action failed")
