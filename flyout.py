"""TFR flyout: a small Windows 11 style panel that opens from the tray icon.

One window with two views:
- main: RAM usage, the feature rows, and a bar with Settings and Exit
- settings: text and panel color (black or white), which features to show,
  Bluetooth Auto-Off, and setup (run it again, or uninstall)

It draws sharp at any display scale and closes on Esc or when you click
somewhere else.
"""

import ctypes
import dataclasses
import logging
import time
import tkinter as tk
import tkinter.font as tkfont
import winreg
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

from PIL import Image, ImageDraw, ImageTk

import bluetooth


log = logging.getLogger("TFR")


# =========================
# Windows API
# =========================

# Own library handles, so these declarations do not clash with pystray's
user32 = ctypes.WinDLL("user32")
shcore = ctypes.WinDLL("shcore")
dwmapi = ctypes.WinDLL("dwmapi")

MONITOR_DEFAULTTONEAREST = 2
MDT_EFFECTIVE_DPI = 0
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_BORDER_COLOR = 34
DWMWCP_ROUND = 2
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
shcore.GetDpiForMonitor.argtypes = (
    wintypes.HMONITOR, ctypes.c_int,
    ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT))
dwmapi.DwmSetWindowAttribute.argtypes = (
    wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)


def enable_dpi_awareness():
    """Draw in real pixels at any display scale, instead of being stretched blurry.

    Must run before any window is created (including the tray icon's).
    """
    try:
        user32.SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    except (AttributeError, OSError):
        log.warning("Could not enable DPI awareness", exc_info=True)


def _monitor_dpi(monitor):
    dpi_x, dpi_y = wintypes.UINT(), wintypes.UINT()
    if shcore.GetDpiForMonitor(monitor, MDT_EFFECTIVE_DPI,
                               ctypes.byref(dpi_x), ctypes.byref(dpi_y)) != 0:
        return 96
    return dpi_x.value


def monitor_at_cursor():
    """(cursor, monitor rect, work area rect, DPI) of the display under the mouse."""
    cursor = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(cursor))
    monitor = user32.MonitorFromPoint(cursor, MONITOR_DEFAULTTONEAREST)

    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(monitor, ctypes.byref(info))

    return cursor, info.rcMonitor, info.rcWork, _monitor_dpi(monitor)


def _style_window(hwnd, border_color):
    """Windows 11 rounded corners and a border in the theme color (ignored on Windows 10)."""
    corner = ctypes.c_int(DWMWCP_ROUND)
    dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                                 ctypes.byref(corner), ctypes.sizeof(corner))

    r, g, b = (int(border_color[i:i + 2], 16) for i in (1, 3, 5))
    colorref = wintypes.DWORD(r | g << 8 | b << 16)
    dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR,
                                 ctypes.byref(colorref), ctypes.sizeof(colorref))


# =========================
# Theme
# =========================

@dataclass(frozen=True)
class Theme:
    background: str
    text: str
    secondary: str
    hover: str
    pressed: str
    track: str
    divider: str
    border: str
    accent: str
    disabled: str   # Text of a control that is turned off


DARK = Theme(
    background="#202020", text="#FFFFFF", secondary="#9D9D9D",
    hover="#2D2D2D", pressed="#292929", track="#3A3A3A",
    divider="#333333", border="#3A3A3A", accent="#4CC2FF", disabled="#717171")

LIGHT = Theme(
    background="#F9F9F9", text="#1A1A1A", secondary="#616161",
    hover="#EDEDED", pressed="#F2F2F2", track="#D9D9D9",
    divider="#E5E5E5", border="#DEDEDE", accent="#005FB8", disabled="#9F9F9F")

# Fill of the color circles in the settings
SWATCH_COLORS = {"black": "#000000", "white": "#FFFFFF"}


def _read_registry(path, name):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except OSError:
        return None


def windows_uses_light_mode():
    """True when Windows (the taskbar) is in light mode."""
    return _read_registry(
        r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        "SystemUsesLightTheme") == 1


def theme_for(panel_color):
    """Colors for a "black" or "white" panel, with the Windows accent color for the bar."""
    light = panel_color == "white"
    theme = LIGHT if light else DARK

    # 8 RGBA colors from lightest to darkest. Windows itself uses a lighter
    # shade on dark backgrounds and a darker shade on light ones.
    palette = _read_registry(
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\Accent",
        "AccentPalette")
    if isinstance(palette, bytes) and len(palette) >= 32:
        index = 4 if light else 1
        r, g, b = palette[index * 4:index * 4 + 3]
        theme = dataclasses.replace(theme, accent=f"#{r:02X}{g:02X}{b:02X}")

    return theme


# =========================
# Smooth shapes
# =========================

# tkinter draws shapes without anti-aliasing, so rounded shapes are drawn by
# Pillow at 4x size and scaled down for smooth edges. A background of None
# means transparent.
SUPERSAMPLE = 4


def _new_image(width, height, background):
    if background is None:
        return Image.new("RGBA", (width, height), (0, 0, 0, 0))
    return Image.new("RGB", (width, height), background)


def rounded_rect_image(width, height, radius, fill, background, outline=None, line=1):
    k = SUPERSAMPLE
    image = _new_image(width * k, height * k, background)
    ImageDraw.Draw(image).rounded_rectangle(
        (0, 0, width * k - 1, height * k - 1), radius * k,
        fill=fill, outline=outline, width=line * k if outline else 0)
    return image.resize((width, height), Image.LANCZOS)


def swatch_image(size, diameter, fill, border, ring, line=1):
    """A color circle on a transparent background, with an optional ring around it."""
    k = SUPERSAMPLE
    image = _new_image(size * k, size * k, None)
    draw = ImageDraw.Draw(image)
    center = size * k / 2

    if ring:
        r = center - line * k / 2
        draw.ellipse((center - r, center - r, center + r, center + r),
                     outline=ring, width=line * k)

    r = diameter * k / 2
    draw.ellipse((center - r, center - r, center + r, center + r),
                 fill=fill, outline=border, width=line * k)

    return image.resize((size, size), Image.LANCZOS)


def switch_image(width, height, on, color, knob_color, line=1):
    """A Windows 11 style toggle switch on a transparent background.

    On: filled track with the knob on the right. Off: outlined track, knob on the left.
    """
    k = SUPERSAMPLE
    w, h = width * k, height * k
    image = _new_image(w, h, None)
    draw = ImageDraw.Draw(image)

    if on:
        draw.rounded_rectangle((0, 0, w - 1, h - 1), h / 2, fill=color)
    else:
        draw.rounded_rectangle((0, 0, w - 1, h - 1), h / 2, outline=color, width=line * k)

    knob = h * 0.55
    center_x = w - h / 2 if on else h / 2
    draw.ellipse((center_x - knob / 2, h / 2 - knob / 2, center_x + knob / 2, h / 2 + knob / 2),
                 fill=knob_color)

    return image.resize((width, height), Image.LANCZOS)


def progress_bar_image(width, height, fraction, track, fill, background):
    k = SUPERSAMPLE
    w, h = width * k, height * k
    image = _new_image(w, h, background)
    draw = ImageDraw.Draw(image)

    draw.rounded_rectangle((0, 0, w - 1, h - 1), h // 2, fill=track)
    filled = max(h, round(w * min(max(fraction, 0.0), 1.0)))
    draw.rounded_rectangle((0, 0, filled - 1, h - 1), h // 2, fill=fill)

    return image.resize((width, height), Image.LANCZOS)


# =========================
# Flyout
# =========================

# Segoe Fluent Icons characters
GEAR = chr(0xE713)
POWER = chr(0xE7E8)
BACK = chr(0xE72B)
CHECK = chr(0xE73E)
CHEVRON_DOWN = chr(0xE70D)


def duration_label(minutes):
    """E.g. "30 minutes", "1 hour", "1.5 hours"."""
    if minutes < 60:
        return f"{minutes} minutes"
    hours = minutes / 60
    return "1 hour" if hours == 1 else f"{hours:g} hours"


@dataclass
class Row:
    """A feature row in the main view."""
    glyph: str                                  # Segoe Fluent Icons character
    label: str
    action: Callable[[], None]
    value: Optional[Callable[[], str]] = None   # Text on the right, e.g. "175%"
    closes: bool = True                         # Close the flyout when clicked
    key: Optional[str] = None                   # Feature id, for the settings checkboxes


@dataclass
class _Target:
    """An area of the canvas that reacts to the mouse."""
    box: tuple                              # x0, y0, x1, y1
    click: Callable[[], None]
    item: Optional[int] = None              # Image that changes with the mouse state
    images: tuple = (None, None, None)      # Normal, hover, pressed (normal None = hidden)
    reveal: tuple = ()                      # Items shown only on hover, like the "Exit" label


class Flyout:
    # Sizes in logical pixels (at 100% display scale)
    WIDTH = 224
    SIDE = 14           # Left/right inset of the content
    EDGE = 5            # Left/right inset of the row highlight
    ROW = 29
    DIVIDER_SPACE = 7
    BASELINE = 34       # Baseline of the big number
    BAR_GAP = 11
    BAR_HEIGHT = 3
    LIST_GAP = 8
    BOTTOM = 5
    LABEL_OFFSET = 24   # From the icon to its label
    ICON_BUTTON = 26    # Highlight square of the Settings, Exit and back buttons
    SETTINGS_TOP = 4
    CAPTION_ROW = 22    # The "Show in panel" line
    SWATCH = 14         # Color circle
    SWATCH_BOX = 22     # Color circle with its selection ring
    CHECKBOX = 15
    SWITCH_WIDTH = 32   # Toggle switches, like "Match Windows mode"
    SWITCH_HEIGHT = 16
    CHEVRON_SPACE = 16  # From a dropdown's value to the right edge, room for its arrow
    DROPDOWN_PADDING = 4  # Above the first and below the last option of a dropdown list
    SCREEN_MARGIN = 12  # Gap to the taskbar and screen edges

    # Font sizes in logical pixels
    NUMBER_FONT = 28
    UNIT_FONT = 14      # The "%" after the number
    LABEL_FONT = 12
    SMALL_FONT = 11
    ICON_FONT = 14
    CHECK_FONT = 10

    REFRESH_MS = 1000
    FOCUS_CHECK_MS = 250
    REOPEN_GUARD_S = 0.5

    def __init__(self, root, rows, read_memory, get_setting, set_setting, on_exit,
                 on_setup=None, on_uninstall=None):
        """rows: the feature rows. read_memory() -> (percent, used_gb, total_gb).

        get_setting(name) / set_setting(name, value) read and save "text_color"
        and "panel_color" ("black" or "white"), "follow_system" (match the
        Windows mode), "features" ({key: shown}), "bluetooth_auto_off" (on or
        off) and "bluetooth_idle_timeout" (minutes, one of
        bluetooth.TIMEOUT_OPTIONS). get_setting("included") is what setup
        included (feature keys and "bluetooth_auto_off"), or None for all; the
        settings offer only those.
        on_exit() quits TFR. on_setup() and on_uninstall() open the setup
        window; without them, the settings leave those rows out.
        """
        self.root = root
        self.rows = rows
        self.read_memory = read_memory
        self.get_setting = get_setting
        self.set_setting = set_setting
        self.on_exit = on_exit
        self.on_setup = on_setup
        self.on_uninstall = on_uninstall

        self.window = None
        self._canvas = None
        self._view = "main"
        self._hwnd = None
        self._hidden_at = 0.0
        self._timer = None
        self._focus_check = None
        self._images = []
        self._bar_photo = None
        self._targets = []
        self._dropdown = None           # The open dropdown list (a window of its own)
        self._swallow_release = False   # The click that closed a dropdown does nothing else

        available = set(tkfont.families(root))

        def pick(*families):
            return next((f for f in families if f in available), "Segoe UI")

        self._display_family = pick("Segoe UI Variable Display Light", "Segoe UI Light")
        self._text_family = pick("Segoe UI Variable Text", "Segoe UI")
        self._title_family = pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
        self._icon_family = pick("Segoe Fluent Icons", "Segoe MDL2 Assets")

    @property
    def is_open(self):
        return self.window is not None

    @property
    def view(self):
        return self._view

    def toggle(self):
        if self.window is not None:
            self.hide()
        # A click on the tray icon first takes focus away (which closes the
        # flyout) and then toggles: don't reopen it right away.
        elif time.monotonic() - self._hidden_at > self.REOPEN_GUARD_S:
            self.show()

    # ---------- Open / close ----------

    def show(self, view="main"):
        if self.window is not None:
            return

        try:
            self._open(view)
        except Exception:
            log.exception("Could not open the flyout")
            self.hide()

    def hide(self):
        self._close_dropdown(refocus=False)
        for timer in (self._timer, self._focus_check):
            if timer is not None:
                self.root.after_cancel(timer)
        self._timer = self._focus_check = None

        if self.window is not None:
            window, self.window = self.window, None
            window.destroy()
            self._hidden_at = time.monotonic()

        self._canvas = None
        self._hwnd = None
        self._images = []
        self._bar_photo = None
        self._targets = []

    def _open(self, view):
        cursor, monitor, work, dpi = monitor_at_cursor()
        self._anchor = (cursor, monitor, work)
        self._scale = dpi / 96
        px = self._px

        window = self.window = tk.Toplevel(self.root)
        window.withdraw()
        window.overrideredirect(True)  # No title bar, no taskbar button
        window.attributes("-topmost", True)

        self._fonts = {
            "big": tkfont.Font(window, family=self._display_family, size=-px(self.NUMBER_FONT)),
            "unit": tkfont.Font(window, family=self._display_family, size=-px(self.UNIT_FONT)),
            "label": tkfont.Font(window, family=self._text_family, size=-px(self.LABEL_FONT)),
            "title": tkfont.Font(window, family=self._title_family, size=-px(self.LABEL_FONT)),
            "small": tkfont.Font(window, family=self._text_family, size=-px(self.SMALL_FONT)),
            "icon": tkfont.Font(window, family=self._icon_family, size=-px(self.ICON_FONT)),
            "check": tkfont.Font(window, family=self._icon_family, size=-px(self.CHECK_FONT)),
        }

        self._render(view)
        window.update_idletasks()

        self._hwnd = int(window.wm_frame(), 16)
        _style_window(self._hwnd, self._theme.border)
        window.deiconify()
        user32.SetForegroundWindow(self._hwnd)
        self._canvas.focus_force()

        window.bind("<Escape>", lambda e: self._close_dropdown() if self._dropdown else self.hide())
        window.bind("<FocusOut>", lambda e: self._schedule_focus_check())

        self._had_focus = False
        self._ticks = 0
        self._timer = self.root.after(self.FOCUS_CHECK_MS, self._tick)

    # ---------- Drawing ----------

    def _px(self, value):
        return round(value * self._scale)

    def _photo(self, image):
        photo = ImageTk.PhotoImage(image, master=self.window)
        self._images.append(photo)  # tkinter drops images nothing refers to
        return photo

    def _render(self, view):
        """Draw a view into the window, replacing what was there."""
        px = self._px
        theme = self._theme = theme_for(self.get_setting("panel_color"))
        width = px(self.WIDTH)
        edge = px(self.EDGE)

        self._close_dropdown()
        if self._canvas is not None:
            self._canvas.destroy()

        self._view = view
        self._images = []
        self._bar_photo = None
        self._targets = []
        self._hovered = None
        self._pressed = None
        self._row_values = []  # (row, text item) refreshed with the live values

        self.window.configure(bg=theme.background)
        canvas = self._canvas = tk.Canvas(
            self.window, width=width, height=1, bg=theme.background,
            highlightthickness=0, borderwidth=0)
        canvas.pack()
        canvas.bind("<Motion>", lambda e: self._set_hover(self._target_at(e.x, e.y)))
        canvas.bind("<Leave>", lambda e: self._set_hover(None))
        canvas.bind("<ButtonPress-1>", self._on_press)
        canvas.bind("<ButtonRelease-1>", self._on_release)

        # Hover and pressed backgrounds shared by the rows and by the icon buttons
        row_size = (width - 2 * edge, px(self.ROW))
        button_size = (px(self.ICON_BUTTON), px(self.ICON_BUTTON))
        self._row_images = tuple(
            self._photo(rounded_rect_image(*row_size, px(4), color, theme.background))
            for color in (theme.hover, theme.pressed))
        self._button_images = tuple(
            self._photo(rounded_rect_image(*button_size, px(4), color, theme.background))
            for color in (theme.hover, theme.pressed))

        if view == "settings":
            height = self._draw_settings(width)
        else:
            height = self._draw_main(width)
        canvas.configure(height=height)

        x, y = self._position(*self._anchor, width, height)
        self.window.geometry(f"{width}x{height}+{x}+{y}")

        if view == "main":
            self.refresh()

        if self._hwnd is not None:  # Switching views in an open window
            _style_window(self._hwnd, theme.border)
            canvas.focus_set()
            self.window.update_idletasks()
            self._hover_under_pointer()

    def _draw_main(self, width):
        px, canvas, theme, fonts = self._px, self._canvas, self._theme, self._fonts
        side, edge = px(self.SIDE), px(self.EDGE)

        # ----- RAM usage -----
        baseline = px(self.BASELINE)
        self._number = canvas.create_text(
            side, baseline + fonts["big"].metrics("descent"), anchor="sw",
            font=fonts["big"], fill=theme.text)
        self._unit = canvas.create_text(
            0, baseline + fonts["unit"].metrics("descent"), anchor="sw",
            text="%", font=fonts["unit"], fill=theme.secondary)

        middle = baseline - px(self.NUMBER_FONT * 0.35)  # Middle of the big digits
        canvas.create_text(
            width - side, middle - px(1), anchor="se",
            text="Memory", font=fonts["small"], fill=theme.secondary)
        self._amount = canvas.create_text(
            width - side, middle + px(1), anchor="ne",
            font=fonts["small"], fill=theme.secondary)

        bar_top = baseline + px(self.BAR_GAP)
        self._bar_size = (width - 2 * side, px(self.BAR_HEIGHT))
        self._bar = canvas.create_image(side, bar_top, anchor="nw")
        self._shown_percent = None
        y = bar_top + px(self.BAR_HEIGHT) + px(self.LIST_GAP)

        # ----- Feature rows (the ones ticked in the settings) -----
        features = self.get_setting("features")
        for row in self.rows:
            if row.key is not None and not features.get(row.key, True):
                continue

            top, bottom = y, y + px(self.ROW)
            middle = (top + bottom) // 2
            highlight = canvas.create_image(edge, top, anchor="nw", state="hidden")
            canvas.create_text(side, middle, anchor="w", text=row.glyph,
                               font=fonts["icon"], fill=theme.text)
            canvas.create_text(side + px(self.LABEL_OFFSET), middle, anchor="w",
                               text=row.label, font=fonts["label"], fill=theme.text)
            if row.value is not None:
                value = canvas.create_text(width - side, middle, anchor="e",
                                           font=fonts["small"], fill=theme.secondary)
                self._row_values.append((row, value))

            self._targets.append(_Target(
                (edge, top, width - edge, bottom), lambda row=row: self._activate(row),
                highlight, (None, *self._row_images)))
            y = bottom

        # ----- Exit on the left, Settings on the right -----
        y = self._draw_divider(y, width)
        middle = y + px(self.ROW) // 2
        icon_half = fonts["icon"].measure(GEAR) // 2
        self._add_icon_button(side + icon_half, middle, POWER, "Exit", "right",
                              self._exit)
        self._add_icon_button(width - side - icon_half, middle, GEAR, "Settings", "left",
                              lambda: self._render("settings"))

        return y + px(self.ROW) + px(self.BOTTOM)

    def _draw_settings(self, width):
        px, canvas, theme, fonts = self._px, self._canvas, self._theme, self._fonts
        side, edge = px(self.SIDE), px(self.EDGE)
        y = px(self.SETTINGS_TOP)

        # ----- Title with a back button -----
        middle = y + px(self.ROW) // 2
        self._add_icon_button(side + fonts["icon"].measure(BACK) // 2, middle, BACK, None, None,
                              lambda: self._render("main"))
        canvas.create_text(side + px(self.LABEL_OFFSET), middle, anchor="w",
                           text="Settings", font=fonts["title"], fill=theme.text)
        y = self._draw_divider(y + px(self.ROW), width)

        # ----- Colors: black or white -----
        for key, label in (("text_color", "Text color"), ("panel_color", "Panel color")):
            middle = y + px(self.ROW) // 2
            canvas.create_text(side, middle, anchor="w", text=label,
                               font=fonts["label"], fill=theme.text)
            self._draw_swatches(key, width - side, middle)
            y += px(self.ROW)

        # ----- Match Windows mode (dark: white text and black panel) -----
        y = self._draw_switch_row(y, width, "Match Windows mode",
                                  self.get_setting("follow_system"), self._toggle_follow_system)

        # Only what setup included (the rest may not work on this computer)
        included = self.get_setting("included")

        def offered(key):
            return included is None or key in included

        # ----- Which features to show -----
        feature_rows = [row for row in self.rows if row.key is not None and offered(row.key)]
        if feature_rows:
            y = self._draw_divider(y, width)
            canvas.create_text(side, y + px(self.CAPTION_ROW) // 2, anchor="w",
                               text="Show in panel", font=fonts["small"], fill=theme.secondary)
            y += px(self.CAPTION_ROW)

        features = self.get_setting("features")
        box_size = px(self.CHECKBOX)
        checked_box = self._photo(rounded_rect_image(
            box_size, box_size, px(4), theme.text, None))
        empty_box = self._photo(rounded_rect_image(
            box_size, box_size, px(4), None, None, theme.secondary, max(1, px(1))))

        for row in feature_rows:
            top, bottom = y, y + px(self.ROW)
            middle = (top + bottom) // 2
            checked = features.get(row.key, True)

            highlight = canvas.create_image(edge, top, anchor="nw", state="hidden")
            canvas.create_image(side, middle, anchor="w",
                                image=checked_box if checked else empty_box)
            if checked:
                canvas.create_text(side + box_size // 2, middle, text=CHECK,
                                   font=fonts["check"], fill=theme.background)
            canvas.create_text(side + px(self.LABEL_OFFSET), middle, anchor="w",
                               text=row.label, font=fonts["label"], fill=theme.text)

            self._targets.append(_Target(
                (edge, top, width - edge, bottom),
                lambda key=row.key: self._toggle_feature(key),
                highlight, (None, *self._row_images)))
            y = bottom

        # ----- Bluetooth Auto-Off -----
        if offered("bluetooth_auto_off"):
            y = self._draw_divider(y, width)
            auto_off = self.get_setting("bluetooth_auto_off")
            y = self._draw_switch_row(y, width, "Bluetooth Auto-Off", auto_off,
                                      self._toggle_bluetooth_auto_off)
            y = self._draw_timeout(y, width, auto_off)

        # ----- Setup -----
        actions = [(label, action) for label, action in (
            ("Run setup again", self.on_setup), ("Uninstall TFR", self.on_uninstall))
            if action is not None]
        if actions:
            y = self._draw_divider(y, width)
        for label, action in actions:
            y = self._draw_action_row(y, width, label, action)

        return y + px(self.BOTTOM)

    def _draw_action_row(self, y, width, label, action):
        """A row that closes the flyout and does something, like opening setup."""
        px, canvas, theme, fonts = self._px, self._canvas, self._theme, self._fonts
        side, edge = px(self.SIDE), px(self.EDGE)
        top, bottom = y, y + px(self.ROW)

        highlight = canvas.create_image(edge, top, anchor="nw", state="hidden")
        canvas.create_text(side, (top + bottom) // 2, anchor="w", text=label,
                           font=fonts["label"], fill=theme.text)

        def click():
            self.hide()
            action()

        self._targets.append(_Target(
            (edge, top, width - edge, bottom), click, highlight, (None, *self._row_images)))
        return bottom

    def _draw_switch_row(self, y, width, label, on, click):
        """A label with a toggle switch on the right; the whole row is clickable."""
        px, canvas, theme, fonts = self._px, self._canvas, self._theme, self._fonts
        side, edge = px(self.SIDE), px(self.EDGE)
        top, bottom = y, y + px(self.ROW)
        middle = (top + bottom) // 2

        highlight = canvas.create_image(edge, top, anchor="nw", state="hidden")
        canvas.create_text(side, middle, anchor="w", text=label,
                           font=fonts["label"], fill=theme.text)
        switch = self._photo(switch_image(
            px(self.SWITCH_WIDTH), px(self.SWITCH_HEIGHT), on,
            theme.text if on else theme.secondary,
            theme.background if on else theme.secondary,
            max(1, px(1))))
        canvas.create_image(width - side, middle, anchor="e", image=switch)

        self._targets.append(_Target(
            (edge, top, width - edge, bottom), click,
            highlight, (None, *self._row_images)))
        return bottom

    def _draw_timeout(self, y, width, enabled):
        """The "Turn off after" dropdown. Its options open in a window of their
        own (see _Dropdown); when Bluetooth Auto-Off is off, it is grayed out
        and does nothing."""
        px, canvas, theme, fonts = self._px, self._canvas, self._theme, self._fonts
        side, edge = px(self.SIDE), px(self.EDGE)
        chosen = self.get_setting("bluetooth_idle_timeout")

        top, bottom = y, y + px(self.ROW)
        middle = (top + bottom) // 2
        highlight = canvas.create_image(edge, top, anchor="nw", state="hidden")
        canvas.create_text(side, middle, anchor="w", text="Turn off after",
                           font=fonts["label"], fill=theme.text if enabled else theme.disabled)
        value_color = theme.secondary if enabled else theme.disabled
        canvas.create_text(width - side - px(self.CHEVRON_SPACE), middle, anchor="e",
                           text=duration_label(chosen), font=fonts["small"], fill=value_color)
        canvas.create_text(width - side, middle, anchor="e", text=CHEVRON_DOWN,
                           font=fonts["check"], fill=value_color)
        if enabled:
            self._targets.append(_Target(
                (edge, top, width - edge, bottom),
                lambda: self._open_timeout_dropdown((edge, top, width - edge, bottom)),
                highlight, (None, *self._row_images)))
        return bottom

    def _draw_divider(self, y, width):
        side = self._px(self.SIDE)
        middle = y + self._px(self.DIVIDER_SPACE) // 2
        self._canvas.create_line(side, middle, width - side, middle, fill=self._theme.divider)
        return y + self._px(self.DIVIDER_SPACE)

    def _add_icon_button(self, center_x, middle, glyph, label, label_side, click):
        """An icon with a square hover highlight; its label shows only on hover."""
        px, canvas, theme, fonts = self._px, self._canvas, self._theme, self._fonts
        size = px(self.ICON_BUTTON)
        x0, y0 = center_x - size // 2, middle - size // 2

        highlight = canvas.create_image(x0, y0, anchor="nw", state="hidden")
        canvas.create_text(center_x, middle, text=glyph, font=fonts["icon"],
                           fill=theme.secondary if label else theme.text)

        reveal = ()
        if label:
            if label_side == "right":
                tip = canvas.create_text(x0 + size + px(2), middle, anchor="w", text=label,
                                         font=fonts["small"], fill=theme.secondary, state="hidden")
            else:
                tip = canvas.create_text(x0 - px(2), middle, anchor="e", text=label,
                                         font=fonts["small"], fill=theme.secondary, state="hidden")
            reveal = (tip,)

        self._targets.append(_Target(
            (x0, y0, x0 + size, y0 + size), click, highlight,
            (None, *self._button_images), reveal))

    def _draw_swatches(self, key, right, middle):
        """Black and white circles; the chosen one has a ring around it."""
        px, canvas, theme = self._px, self._canvas, self._theme
        size, line = px(self.SWATCH_BOX), max(1, px(1))
        top = middle - size // 2
        chosen = self.get_setting(key)

        def image(color, ring):
            return self._photo(swatch_image(
                size, px(self.SWATCH), SWATCH_COLORS[color], theme.track, ring, line))

        for index, color in enumerate(("white", "black")):  # Right to left
            x1 = right - index * (size + px(2))
            x0 = x1 - size

            if color == chosen:
                images = (image(color, theme.text),) * 3
            else:
                hover = image(color, theme.secondary)
                images = (image(color, None), hover, hover)

            item = canvas.create_image(x0, top, anchor="nw", image=images[0])
            self._targets.append(_Target(
                (x0, top, x1, top + size), lambda color=color: self._choose(key, color),
                item, images))

    def _position(self, cursor, monitor, work, width, height):
        margin = self._px(self.SCREEN_MARGIN)

        if work.left > monitor.left:          # Taskbar on the left
            x = work.left + margin
        elif work.right < monitor.right:      # Taskbar on the right
            x = work.right - width - margin
        else:                                 # Centered on the click
            x = cursor.x - width // 2
        x = min(max(x, work.left + margin), work.right - width - margin)

        if work.bottom < monitor.bottom:      # Taskbar at the bottom
            y = work.bottom - height - margin
        elif work.top > monitor.top:          # Taskbar at the top
            y = work.top + margin
        else:                                 # Next to the click
            y = cursor.y - height - margin
        y = min(max(y, work.top + margin), work.bottom - height - margin)

        return x, y

    # ---------- Actions ----------

    def _activate(self, row):
        if row.closes:
            self.hide()

        row.action()

        if not row.closes:
            self.refresh()

    def _exit(self):
        self.hide()
        self.on_exit()

    def _choose(self, key, color):
        self.set_setting(key, color)
        self._render("settings")

    def _toggle_follow_system(self):
        self.set_setting("follow_system", not self.get_setting("follow_system"))
        self._render("settings")

    def _toggle_feature(self, key):
        features = dict(self.get_setting("features"))
        features[key] = not features.get(key, True)
        self.set_setting("features", features)
        self._render("settings")

    def _toggle_bluetooth_auto_off(self):
        self.set_setting("bluetooth_auto_off", not self.get_setting("bluetooth_auto_off"))
        self._render("settings")

    def _open_timeout_dropdown(self, box):
        """box: the "Turn off after" row, in canvas coordinates."""
        x, y = self._canvas.winfo_rootx(), self._canvas.winfo_rooty()
        self._dropdown = _Dropdown(
            self, [(minutes, duration_label(minutes)) for minutes in bluetooth.TIMEOUT_OPTIONS],
            self.get_setting("bluetooth_idle_timeout"),
            (x + box[0], y + box[1], x + box[2], y + box[3]),
            self._choose_timeout)

    def _choose_timeout(self, minutes):
        self._close_dropdown()
        if minutes != self.get_setting("bluetooth_idle_timeout"):
            self.set_setting("bluetooth_idle_timeout", minutes)
        self._render("settings")

    def _close_dropdown(self, refocus=True):
        dropdown, self._dropdown = self._dropdown, None
        if dropdown is None:
            return
        # Give focus back first: when a focused window goes away, Windows may
        # activate another program's window, and that would close the flyout
        if refocus and self._hwnd is not None:
            user32.SetForegroundWindow(self._hwnd)
            self._canvas.focus_force()
        dropdown.close()

    # ---------- Live values ----------

    def refresh(self):
        if self.window is None or self._view != "main":
            return

        canvas = self._canvas
        percent, used_gb, total_gb = self.read_memory()

        if percent != self._shown_percent:
            text = str(percent)
            canvas.itemconfigure(self._number, text=text)
            unit_x = self._px(self.SIDE) + self._fonts["big"].measure(text) + self._px(2)
            canvas.coords(self._unit, unit_x, canvas.coords(self._unit)[1])

            self._bar_photo = ImageTk.PhotoImage(progress_bar_image(
                *self._bar_size, percent / 100,
                self._theme.track, self._theme.accent, self._theme.background),
                master=self.window)
            canvas.itemconfigure(self._bar, image=self._bar_photo)
            self._shown_percent = percent

        canvas.itemconfigure(self._amount, text=f"{used_gb:.1f} / {total_gb:.1f} GB")

        for row, item in self._row_values:
            try:
                canvas.itemconfigure(item, text=row.value())
            except Exception:
                log.exception("Could not read the value for %s", row.label)

    def _tick(self):
        self._timer = None
        if self.window is None:
            return

        if not self._check_focus():
            return

        self._ticks += 1
        if self._ticks * self.FOCUS_CHECK_MS >= self.REFRESH_MS:
            self._ticks = 0
            self.refresh()

        self._timer = self.root.after(self.FOCUS_CHECK_MS, self._tick)

    def _schedule_focus_check(self):
        """After focus leaves, check shortly whether another window took over."""
        if self._focus_check is not None:
            self.root.after_cancel(self._focus_check)
        self._focus_check = self.root.after(50, self._run_focus_check)

    def _run_focus_check(self):
        self._focus_check = None
        self._check_focus()

    def _check_focus(self):
        """Close when another window is activated. Returns False if it closed."""
        if self.window is None:
            return False

        # The flyout or its open dropdown list
        ours = (self._hwnd, self._dropdown.hwnd if self._dropdown else None)
        if self._hwnd is None or user32.GetForegroundWindow() in ours:
            self._had_focus = True
            return True

        # Only close after having had focus: if Windows refused to give the
        # flyout focus, closing now would make it vanish right after opening.
        if self._had_focus:
            self.hide()
            return False

        return True

    # ---------- Mouse ----------

    def _target_at(self, x, y):
        for index, target in enumerate(self._targets):
            x0, y0, x1, y1 = target.box
            if x0 <= x < x1 and y0 <= y < y1:
                return index
        return None

    def _show_state(self, index, state):
        """state: 0 normal, 1 hover, 2 pressed."""
        target, canvas = self._targets[index], self._canvas

        if target.item is not None:
            image = target.images[state]
            if image is None:
                canvas.itemconfigure(target.item, state="hidden")
            else:
                canvas.itemconfigure(target.item, image=image, state="normal")

        for item in target.reveal:
            canvas.itemconfigure(item, state="hidden" if state == 0 else "normal")

    def _set_hover(self, index):
        if index == self._hovered or self.window is None:
            return
        if self._hovered is not None:
            self._show_state(self._hovered, 0)
        if index is not None:
            self._show_state(index, 1)
        self._hovered = index

    def _hover_under_pointer(self):
        canvas = self._canvas
        x = canvas.winfo_pointerx() - canvas.winfo_rootx()
        y = canvas.winfo_pointery() - canvas.winfo_rooty()
        self._set_hover(self._target_at(x, y))

    def _on_press(self, event):
        # A click outside an open dropdown list only closes it
        if self._dropdown is not None:
            self._close_dropdown()
            self._swallow_release = True
            return

        self._pressed = self._target_at(event.x, event.y)
        if self._pressed is not None:
            self._set_hover(self._pressed)
            self._show_state(self._pressed, 2)

    def _on_release(self, event):
        if self._swallow_release:
            self._swallow_release = False
            return

        pressed, self._pressed = self._pressed, None
        if pressed is None or self.window is None:
            return

        self._show_state(pressed, 1)
        if self._target_at(event.x, event.y) != pressed:
            self._set_hover(self._target_at(event.x, event.y))
            return  # Released outside: cancel, like a normal button

        try:
            self._targets[pressed].click()
        except Exception:
            log.exception("Flyout action failed")


class _Dropdown:
    """The options of a dropdown, in a small window of its own over the flyout.

    Like a Windows 11 combo box: the chosen option lies over the dropdown row,
    and the flyout keeps its size. A click on an option chooses it; Esc, or a
    click on the flyout, closes the list.
    """

    def __init__(self, flyout, options, chosen, row, on_choose):
        """options: [(value, label)]. row: the dropdown row on screen (x0, y0, x1, y1)."""
        self.on_choose = on_choose
        px, theme, fonts = flyout._px, flyout._theme, flyout._fonts
        side, edge, row_height = px(Flyout.SIDE), px(Flyout.EDGE), px(Flyout.ROW)
        padding = px(Flyout.DROPDOWN_PADDING)

        label_x = side + px(Flyout.LABEL_OFFSET)
        width = self.width = (
            label_x + max(fonts["label"].measure(label) for _, label in options) + side)
        height = 2 * padding + row_height * len(options)

        # Right edge on the row's, the chosen option over the row, inside the work area
        index = next((i for i, (value, _) in enumerate(options) if value == chosen), 0)
        _cursor, _monitor, work = flyout._anchor
        margin = px(Flyout.SCREEN_MARGIN)
        x = row[2] - width
        y = row[1] - padding - index * row_height
        y = min(max(y, work.top + margin), work.bottom - height - margin)

        window = self.window = tk.Toplevel(flyout.window)
        window.withdraw()
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.configure(bg=theme.background)
        canvas = self.canvas = tk.Canvas(
            window, width=width, height=height, bg=theme.background,
            highlightthickness=0, borderwidth=0)
        canvas.pack()

        # Hover and pressed backgrounds (kept here: tkinter drops images nothing refers to)
        self._images = [
            ImageTk.PhotoImage(rounded_rect_image(
                width - 2 * edge, row_height, px(4), color, theme.background), master=window)
            for color in (theme.hover, theme.pressed)]

        self._rows = []  # (top, bottom, highlight item, value)
        for i, (value, label) in enumerate(options):
            top = padding + i * row_height
            middle = top + row_height // 2
            highlight = canvas.create_image(edge, top, anchor="nw", state="hidden")
            if value == chosen:
                canvas.create_text(side, middle, anchor="w", text=CHECK,
                                   font=fonts["check"], fill=theme.text)
            canvas.create_text(label_x, middle, anchor="w", text=label,
                               font=fonts["label"], fill=theme.text)
            self._rows.append((top, top + row_height, highlight, value))

        self._pressed = None
        canvas.bind("<Motion>", self._on_motion)
        canvas.bind("<Leave>", lambda e: self._highlight(None))
        canvas.bind("<ButtonPress-1>", self._on_press)
        canvas.bind("<ButtonRelease-1>", self._on_release)
        window.bind("<Escape>", lambda e: flyout._close_dropdown())
        window.bind("<FocusOut>", lambda e: flyout._schedule_focus_check())

        window.geometry(f"{width}x{height}+{x}+{y}")
        window.update_idletasks()
        self.hwnd = int(window.wm_frame(), 16)
        _style_window(self.hwnd, theme.border)
        window.deiconify()
        user32.SetForegroundWindow(self.hwnd)
        canvas.focus_force()

    def close(self):
        self.window.destroy()

    def _row_at(self, x, y):
        if 0 <= x < self.width:
            for index, (top, bottom, _, _) in enumerate(self._rows):
                if top <= y < bottom:
                    return index
        return None

    def _highlight(self, index, pressed=False):
        """Show the hover (or pressed) background on one option, or on none."""
        for i, (_, _, item, _) in enumerate(self._rows):
            if i == index:
                self.canvas.itemconfigure(item, image=self._images[pressed], state="normal")
            else:
                self.canvas.itemconfigure(item, state="hidden")

    def _on_motion(self, event):
        index = self._row_at(event.x, event.y)
        self._highlight(index, pressed=index is not None and index == self._pressed)

    def _on_press(self, event):
        self._pressed = self._row_at(event.x, event.y)
        self._highlight(self._pressed, pressed=True)

    def _on_release(self, event):
        pressed, self._pressed = self._pressed, None
        index = self._row_at(event.x, event.y)
        if pressed is None or index != pressed:
            self._highlight(index)  # Released elsewhere: cancel, like a normal button
            return

        try:
            self.on_choose(self._rows[index][3])
        except Exception:
            log.exception("Dropdown action failed")
