"""TFR flyout: a small Windows 11 style panel that opens from the tray icon.

One window with two views:
- main: RAM usage, the feature rows, and a bar with Settings and Exit
- settings: text and panel color (black or white), which features to show,
  and Bluetooth Auto-Off

It opens centered over the TFR icon and slides in from behind the taskbar,
like Windows 11's own taskbar flyouts, with a subtle shadow (shadow.py). It draws
sharp at any display scale and closes on Esc or when you click somewhere else.
"""

import _tkinter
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
import shadow


log = logging.getLogger("TFR")


# =========================
# Windows API
# =========================

# Own library handles, so these declarations do not clash with pystray's
user32 = ctypes.WinDLL("user32")
shcore = ctypes.WinDLL("shcore")
shell32 = ctypes.WinDLL("shell32")

MONITOR_DEFAULTTONEAREST = 2
MDT_EFFECTIVE_DPI = 0
DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
ABM_GETTASKBARPOS = 5
# The taskbar's side of the screen
ABE_LEFT, ABE_TOP, ABE_RIGHT, ABE_BOTTOM = 0, 1, 2, 3


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    ]


class APPBARDATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uCallbackMessage", wintypes.UINT),
        ("uEdge", wintypes.UINT),
        ("rc", wintypes.RECT),
        ("lParam", wintypes.LPARAM),
    ]


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class NOTIFYICONIDENTIFIER(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("guidItem", GUID),
    ]


user32.FindWindowExW.argtypes = (
    wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
user32.FindWindowExW.restype = wintypes.HWND
user32.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
user32.MonitorFromPoint.argtypes = (wintypes.POINT, wintypes.DWORD)
user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.MonitorFromRect.argtypes = (ctypes.POINTER(wintypes.RECT), wintypes.DWORD)
user32.MonitorFromRect.restype = wintypes.HMONITOR
user32.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MONITORINFO))
user32.GetForegroundWindow.restype = wintypes.HWND
user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
user32.SetProcessDpiAwarenessContext.argtypes = (ctypes.c_void_p,)
shcore.GetDpiForMonitor.argtypes = (
    wintypes.HMONITOR, ctypes.c_int,
    ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT))
shell32.SHAppBarMessage.argtypes = (wintypes.DWORD, ctypes.POINTER(APPBARDATA))
shell32.SHAppBarMessage.restype = ctypes.c_size_t
shell32.Shell_NotifyIconGetRect.argtypes = (
    ctypes.POINTER(NOTIFYICONIDENTIFIER), ctypes.POINTER(wintypes.RECT))
shell32.Shell_NotifyIconGetRect.restype = ctypes.c_long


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


def _as_tuple(rect):
    return rect.left, rect.top, rect.right, rect.bottom


def _monitor_info(monitor):
    """(whole screen, work area, DPI) of a monitor; the rectangles as (left, top, right, bottom)."""
    info = MONITORINFO()
    info.cbSize = ctypes.sizeof(MONITORINFO)
    user32.GetMonitorInfoW(monitor, ctypes.byref(info))
    return _as_tuple(info.rcMonitor), _as_tuple(info.rcWork), _monitor_dpi(monitor)


def taskbar_position():
    """The main taskbar: (side of the screen, rectangle), or None without a taskbar.

    The rectangle is where the taskbar sits when shown, also while it is
    auto-hidden.
    """
    data = APPBARDATA()
    data.cbSize = ctypes.sizeof(APPBARDATA)
    if not shell32.SHAppBarMessage(ABM_GETTASKBARPOS, ctypes.byref(data)):
        return None
    return data.uEdge, _as_tuple(data.rc)


def cursor_position():
    """Capture the tray click before dispatching to the UI thread."""
    point = wintypes.POINT()
    if user32.GetCursorPos(ctypes.byref(point)):
        return point.x, point.y
    return None


def _tray_on_left(area):
    """Prefer the actual notification area, then Explorer's window layout."""
    bar = user32.FindWindowExW(None, None, "Shell_TrayWnd", None)
    if not bar:
        return False
    tray = user32.FindWindowExW(bar, None, "TrayNotifyWnd", None)
    rect = wintypes.RECT()
    if tray and user32.GetWindowRect(tray, ctypes.byref(rect)) and rect.left < rect.right:
        return rect.left + rect.right < area[0] + area[2]
    return bool(user32.GetWindowLongW(bar, -20) & 0x00400000)  # GWL_EXSTYLE, WS_EX_LAYOUTRTL


def notify_icon_rect(hwnd, uid=0):
    """Where a tray icon is on the screen (left, top, right, bottom), or None.

    hwnd, uid: the window and number the icon was added with.
    """
    icon = NOTIFYICONIDENTIFIER()
    icon.cbSize = ctypes.sizeof(NOTIFYICONIDENTIFIER)
    icon.hWnd = hwnd
    icon.uID = uid
    rect = wintypes.RECT()
    if shell32.Shell_NotifyIconGetRect(ctypes.byref(icon), ctypes.byref(rect)) != 0:
        return None
    return _as_tuple(rect)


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
    shadow: float   # Strength of the shadow (1 = as in Windows' dark mode)


def _mix(base, color, amount):
    """How color looks laid over base at a strength from 0 to 1, as "#RRGGBB"."""
    def channels(c):
        return (int(c[i:i + 2], 16) for i in (1, 3, 5))

    return "#" + "".join(f"{round(b + (c - b) * amount):02X}"
                         for b, c in zip(channels(base), channels(color)))


def _theme(background, text, accent, shadow_strength, grays):
    """A theme whose grays are the text color laid over the background, at the
    strengths in grays, so they always suit the panel and text colors."""
    return Theme(background=background, text=text, accent=accent, shadow=shadow_strength,
                 **{name: _mix(background, text, amount) for name, amount in grays.items()})


# The black panel is the color of Windows 11's dark taskbar, with its white text
DARK = _theme("#242424", "#FFFFFF", "#4CC2FF", 1.0, {
    "secondary": 0.76, "hover": 0.058, "pressed": 0.04, "track": 0.117,
    "divider": 0.085, "border": 0.20, "disabled": 0.363})

# Shadows are lighter in light mode, as in Windows' own design guidance
LIGHT = _theme("#F9F9F9", "#1A1A1A", "#005FB8", 0.5, {
    "secondary": 0.68, "hover": 0.054, "pressed": 0.031, "track": 0.143,
    "divider": 0.09, "border": 0.121, "disabled": 0.404})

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
    # Icon button on the right instead of a value: (glyph, click).
    # Clicking it closes the flyout.
    button: Optional[tuple] = None


@dataclass
class _Target:
    """An area of the canvas that reacts to the mouse."""
    box: tuple                              # x0, y0, x1, y1
    click: Callable[[], None]
    item: Optional[int] = None              # Image that changes with the mouse state
    images: tuple = (None, None, None)      # Normal, hover, pressed (normal None = hidden)
    reveal: tuple = ()                      # Items shown only on hover, like the "Exit" label


@dataclass(frozen=True)
class _Place:
    """Where the flyout opens."""
    edge: int                   # The taskbar's side of the screen (ABE_*)
    area: tuple                 # The screen without the taskbar: left, top, right, bottom
    scale: float                # Display scale (1.0 = 100%)
    icon: Optional[tuple]       # Middle of the TFR icon (x, y), when it is on the taskbar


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
    TASKBAR_GAP = 11

    def __init__(self, root, rows, read_memory, get_setting, set_setting, on_exit,
                 on_setup=None, on_uninstall=None, icon_rect=None):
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
        icon_rect() -> where the TFR tray icon is on the screen (left, top,
        right, bottom), or None; the flyout opens centered over it.
        """
        self.root = root
        self.rows = rows
        self.read_memory = read_memory
        self.get_setting = get_setting
        self.set_setting = set_setting
        self.on_exit = on_exit
        self.on_setup = on_setup
        self.on_uninstall = on_uninstall
        self.icon_rect = icon_rect

        self.window = None
        self._canvas = None
        self._view = "main"
        self._hwnd = None
        self._shadow = None             # Edge and shadow (shadow.Shadow), under the window
        self._place = None
        self._rect = None               # The window on screen: x, y, width, height
        self._frame = None
        self._away = 0.0
        self._closing = False
        self._dismissed = 0.0
        self._timer = None
        self._focus_check = None
        self._environment = 0
        self._font_scale = self._highlight_style = None
        self._images = []
        self._bar_photo = None
        self._targets = []
        self._dropdown = None           # The open dropdown list (a window of its own)
        self._swallow_release = False   # The click that closed a dropdown does nothing else

        available = set(tkfont.families(root))

        def pick(*families):
            return next((f for f in families if f in available), "Segoe UI")

        self._display_family = pick("Segoe UI Variable Display", "Segoe UI")
        self._text_family = pick("Segoe UI Variable Text", "Segoe UI")
        self._title_family = pick("Segoe UI Variable Text Semibold", "Segoe UI Semibold")
        self._icon_family = pick("Segoe Fluent Icons", "Segoe MDL2 Assets")

    @property
    def is_open(self):
        return self.window is not None

    @property
    def view(self):
        return self._view

    def toggle(self, clicked=None, point=None):
        # A tray click can deactivate us before its button-up arrives.
        if clicked is not None and clicked - self._dismissed < 0.15:
            return
        if self._closing:
            user32.SetForegroundWindow(self._hwnd)
            self._canvas.focus_force()
            self._animate(True)
        elif self.is_open:
            self.hide()
        else:
            self.show(point=point)

    # ---------- Open / close ----------

    def show(self, view="main", point=None):
        if self.window is not None:
            return

        try:
            self._open(view, point)
        except Exception:
            log.exception("Could not open the flyout")
            self.hide(animate=False)

    def hide(self, animate=True):
        """Close the flyout; animate: slide it away behind the taskbar first."""
        if self._closing and animate:
            return
        self._close_dropdown(refocus=False)
        if animate and self._shadow is not None and shadow.animations_enabled():
            try:
                if self._frame is not None:
                    self._animate(False)
                    return
                if self._snapshot():
                    self._shadow.show(self._place.area, self._hwnd)
                    if shadow.cloak(self._hwnd, True):
                        self._animate(False)
                        return
            except Exception:
                log.exception("Could not slide the flyout out")
        self._destroy()

    def _destroy(self):
        for timer in (self._timer, self._focus_check, self._frame):
            if timer is not None:
                self.root.after_cancel(timer)
        self._timer = self._focus_check = self._frame = None
        self._closing = False
        self._away = 0.0
        window, self.window = self.window, None
        if window is not None:
            window.destroy()
        if self._shadow is not None:
            self._shadow.close()
            self._shadow = None
        self._canvas = self._hwnd = self._bar_photo = None
        self._images = []
        self._targets = []
        self._swallow_release = False

    def _snapshot(self):
        image = shadow.picture(self._hwnd, *self._rect[2:])
        if image is None:
            return False
        self._draw_shadow(image)
        return True

    def _animate(self, opening):
        """Reverse from the current offset without capturing a cloaked window."""
        if self._frame is not None:
            self.root.after_cancel(self._frame)
        self._closing = not opening
        start = time.perf_counter()
        initial = self._away
        end = 0.0 if opening else 1.0
        seconds = shadow.OPEN_SECONDS if opening else shadow.CLOSE_SECONDS
        ease = shadow.EASE_OUT if opening else shadow.EASE_IN
        distance = self._slide_distance()

        def step():
            self._frame = None
            try:
                elapsed = time.perf_counter() - start
                t = min(1.0, elapsed / (seconds * max(0.1, abs(end - initial))))
                self._away = initial + (end - initial) * ease(t)
                offset = tuple(round(d * self._away) for d in distance)
                self._shadow.show(self._place.area, self._hwnd, offset)
                if t < 1:
                    self._frame = self.root.after(8, step)
                elif opening:
                    # The opaque live canvas covers the snapshot completely.
                    shadow.cloak(self._hwnd, False)
                    self._hover_under_pointer()
                else:
                    self._destroy()
            except Exception:
                log.exception("Flyout animation failed")
                self._destroy()

        step()

    def _draw_shadow(self, picture=None):
        theme = self._theme
        self._shadow.draw(self._rect, self._scale, theme.background, theme.border,
                          theme.shadow, picture)

    def _draw_now(self):
        """Let tkinter draw the window now. Only drawing events run: no timers,
        so no other action (like a second click on the icon) starts in between."""
        while self.root.tk.dooneevent(_tkinter.WINDOW_EVENTS | _tkinter.DONT_WAIT):
            pass
        self.window.update_idletasks()

    def _locate(self):
        """Which side the taskbar is on, and the screen without it. Taken from
        the taskbar itself, not the screen's work area: with an auto-hiding
        taskbar, the work area includes the taskbar's place."""
        try:
            rect = self.icon_rect() if self.icon_rect else None
        except Exception:
            log.exception("Could not find the tray icon")
            rect = None
        taskbar = taskbar_position()
        # ABM_GETTASKBARPOS only describes the main taskbar. Prefer a
        # secondary taskbar when the shell actually locates the icon on it.
        if rect and (taskbar is None or not taskbar[1][0] <= rect[0] < taskbar[1][2]
                     or rect[1] < taskbar[1][1]):
            hwnd = None
            while True:
                hwnd = user32.FindWindowExW(None, hwnd, "Shell_SecondaryTrayWnd", None)
                if not hwnd:
                    break
                bounds = wintypes.RECT()
                if (user32.GetWindowRect(hwnd, ctypes.byref(bounds))
                        and bounds.left <= rect[0] < bounds.right
                        and bounds.top <= rect[1] < bounds.bottom):
                    taskbar = ABE_BOTTOM, _as_tuple(bounds)
                    break
        if taskbar is None:
            # No taskbar (Explorer is not running): the bottom of the screen with the mouse
            cursor = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(cursor))
            _screen, work, dpi = _monitor_info(
                user32.MonitorFromPoint(cursor, MONITOR_DEFAULTTONEAREST))
            return _Place(ABE_BOTTOM, work, dpi / 96, None)

        edge, bar = taskbar
        monitor = user32.MonitorFromRect(ctypes.byref(wintypes.RECT(*bar)),
                                         MONITOR_DEFAULTTONEAREST)
        (left, top, right, bottom), _work, dpi = _monitor_info(monitor)
        if edge not in (ABE_LEFT, ABE_TOP, ABE_RIGHT):
            edge = ABE_BOTTOM
        if edge == ABE_BOTTOM and bar[3] > bottom:
            # A hidden secondary bar may be parked just below its monitor.
            bar = (left, bottom - (bar[3] - bar[1]), right, bottom)
        area = {ABE_BOTTOM: (left, top, right, bar[1]), ABE_TOP: (left, bar[3], right, bottom),
                ABE_LEFT: (bar[2], top, right, bottom), ABE_RIGHT: (left, top, bar[0], bottom)}[edge]

        return _Place(edge, area, dpi / 96, self._icon_middle(rect, edge, area, (left, top, right, bottom)))

    @staticmethod
    def _icon_middle(rect, edge, area, screen):
        """Middle of the TFR icon (x, y), or None when it is not on the taskbar
        (hidden with the other icons behind the ^ button)."""
        if rect is None:
            return None

        x, y = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        left, top, right, bottom = screen
        # Past the area, on the taskbar's side. (An auto-hidden taskbar reports
        # its icons where it hides, past the screen's edge.)
        if edge == ABE_BOTTOM:
            on_taskbar = left <= x < right and y >= area[3]
        elif edge == ABE_TOP:
            on_taskbar = left <= x < right and y < area[1]
        elif edge == ABE_LEFT:
            on_taskbar = top <= y < bottom and x < area[0]
        else:
            on_taskbar = top <= y < bottom and x >= area[2]
        return (x, y) if on_taskbar else None

    def _slide_distance(self):
        """From the flyout's place to just behind the taskbar's edge: (dx, dy)."""
        x, y, width, height = self._rect
        left, top, right, bottom = self._place.area
        return {ABE_BOTTOM: (0, bottom - y), ABE_TOP: (0, top - (y + height)),
                ABE_LEFT: (left - (x + width), 0), ABE_RIGHT: (right - x, 0)}[self._place.edge]

    def environment_changed(self):
        """Called by the tray thread. Leave all Tk and display work to the UI."""
        self._environment += 1

    def _open(self, view, point=None):
        self._located = self._environment
        self._next_check = time.monotonic() + 30
        self._place = self._locate()
        if point is not None:
            self._place = self._anchor_click(self._place, point)
        self._scale = self._place.scale
        px = self._px

        window = self.window = tk.Toplevel(self.root)
        window.withdraw()
        window.overrideredirect(True)  # No title bar, no taskbar button
        window.attributes("-topmost", True)

        if self._font_scale != self._scale:
            self._fonts = {
                "big": tkfont.Font(self.root, family=self._display_family, size=-px(self.NUMBER_FONT)),
                "unit": tkfont.Font(self.root, family=self._display_family, size=-px(self.UNIT_FONT)),
                "label": tkfont.Font(self.root, family=self._text_family, size=-px(self.LABEL_FONT)),
                "title": tkfont.Font(self.root, family=self._title_family, size=-px(self.LABEL_FONT)),
                "small": tkfont.Font(self.root, family=self._text_family, size=-px(self.SMALL_FONT)),
                "icon": tkfont.Font(self.root, family=self._icon_family, size=-px(self.ICON_FONT)),
                "check": tkfont.Font(self.root, family=self._icon_family, size=-px(self.CHECK_FONT)),
            }
            self._font_scale = self._scale

        self._render(view)
        window.update_idletasks()

        self._hwnd = int(window.wm_frame(), 16)
        shadow.cut_corners(self._hwnd, *self._rect[2:], self._scale)
        sliding = shadow.animations_enabled()
        cloaked = shadow.cloak(self._hwnd, True)
        sliding = sliding and cloaked
        window.deiconify()
        user32.SetForegroundWindow(self._hwnd)
        self._canvas.focus_force()

        self._shadow = shadow.Shadow()
        if cloaked:
            self._draw_now()
        self._had_focus = user32.GetForegroundWindow() == self._hwnd
        window.bind("<Escape>", lambda e: self._close_dropdown() if self._dropdown else self.hide())
        window.bind("<FocusOut>", lambda e: self._schedule_focus_check())
        for key in ("Tab", "Shift-Tab", "Up", "Down", "Return", "space"):
            window.bind(f"<{key}>", self._navigate)
        self._timer = self.root.after(self.REFRESH_MS, self._tick)
        if sliding and self._snapshot():
            self._away = 1.0
            self._animate(True)
            return
        self._draw_shadow()
        self._shadow.show(self._place.area, self._hwnd)
        if cloaked:
            shadow.cloak(self._hwnd, False)
        self._hover_under_pointer()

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
        if self._highlight_style != (theme, self._scale):
            def highlights(w, h):
                return tuple(ImageTk.PhotoImage(
                    rounded_rect_image(w, h, px(4), color, theme.background), master=self.root)
                    for color in (theme.hover, theme.pressed))

            self._row_images = highlights(width - 2 * edge, px(self.ROW))
            self._button_images = highlights(px(self.ICON_BUTTON), px(self.ICON_BUTTON))
            self._highlight_style = theme, self._scale

        if view == "settings":
            height = self._draw_settings(width)
        else:
            height = self._draw_main(width)
        canvas.configure(height=height)

        x, y = self._position(width, height)
        self._rect = (x, y, width, height)
        self.window.geometry(f"{width}x{height}+{x}+{y}")

        if view == "main":
            self.refresh()

        if self._hwnd is not None:  # Switching views in an open window
            canvas.focus_set()
            self.window.update_idletasks()
            shadow.cut_corners(self._hwnd, width, height, self._scale)
            if self._shadow is not None:
                self._draw_shadow()
                self._shadow.show(self._place.area, self._hwnd)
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
        self._shown_values = {}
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
            if row.button is not None:
                # Added before the row, so a click on the button goes to it
                glyph, click = row.button
                center = width - side - fonts["icon"].measure(glyph) // 2
                self._add_icon_button(center, middle, glyph, None, None,
                                      lambda click=click: self._press_row_button(click),
                                      color=theme.secondary)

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
        self._canvas.create_line(side, middle, width - side, middle, fill=self._theme.divider,
                                 width=max(1, self._px(1)))
        return y + self._px(self.DIVIDER_SPACE)

    def _add_icon_button(self, center_x, middle, glyph, label, label_side, click, color=None):
        """An icon with a square hover highlight; its label (if any) shows only on hover.

        color: of the icon; by default dim with a label, full text color without.
        """
        px, canvas, theme, fonts = self._px, self._canvas, self._theme, self._fonts
        size = px(self.ICON_BUTTON)
        x0, y0 = center_x - size // 2, middle - size // 2

        if color is None:
            color = theme.secondary if label else theme.text
        highlight = canvas.create_image(x0, y0, anchor="nw", state="hidden")
        canvas.create_text(center_x, middle, text=glyph, font=fonts["icon"], fill=color)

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

    @staticmethod
    def _anchor_click(place, point):
        # Explorer can report mirrored coordinates on RTL taskbars. Keep
        # accurate icon centers, but trust a click on the bar over a stale rect.
        left, top, right, bottom = place.area
        x, y = point
        if not (left <= x < right and (
                (place.edge == ABE_BOTTOM and y >= bottom) or
                (place.edge == ABE_TOP and y < top))):
            return place
        if place.icon and abs(place.icon[0] - x) <= 24 * place.scale:
            return place
        return dataclasses.replace(place, icon=point)

    def _position(self, width, height):
        """A margin away from the taskbar, centered over the TFR icon, and kept
        a margin inside the screen. Without the icon on the taskbar: in the
        corner by the end of the taskbar, where Quick Settings opens."""
        margin = self._px(self.SCREEN_MARGIN)
        gap = self._px(self.TASKBAR_GAP)
        left, top, right, bottom = self._place.area
        edge, icon = self._place.edge, self._place.icon

        if edge in (ABE_BOTTOM, ABE_TOP):
            if icon:
                x = icon[0] - width // 2
            else:
                x = left + margin if _tray_on_left(self._place.area) else right - margin - width
            y = top + gap if edge == ABE_TOP else bottom - gap - height
        else:
            x = left + gap if edge == ABE_LEFT else right - gap - width
            y = icon[1] - height // 2 if icon else bottom - margin - height

        x = max(min(x, right - gap - width), left + gap)
        y = max(min(y, bottom - gap - height), top + gap)
        return x, y

    # ---------- Actions ----------

    def _activate(self, row):
        if row.closes:
            self.hide()

        row.action()

        if not row.closes:
            self.refresh()

    def _press_row_button(self, click):
        self.hide()
        click()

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

    def refresh(self, *, rows=True):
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

        def update(item, value):
            if self._shown_values.get(item) != value:
                canvas.itemconfigure(item, text=value)
                self._shown_values[item] = value

        update(self._amount, f"{used_gb:.1f} / {total_gb:.1f} GB")

        if not rows:
            return
        for row, item in self._row_values:
            try:
                update(item, row.value())
            except Exception:
                log.exception("Could not read the value for %s", row.label)

    def _tick(self):
        self._timer = None
        if self.window is None:
            return

        if not self._check_focus():
            return

        changed = self._located != self._environment or time.monotonic() >= self._next_check
        if changed and not self._closing:
            self._located = self._environment
            self._next_check = time.monotonic() + 30
            place = self._locate()
            if (place.area, place.scale, place.edge) != (
                    self._place.area, self._place.scale, self._place.edge):
                # The old clipping region is no longer safe after a display change.
                self.hide(animate=False)
                return
            if theme_for(self.get_setting("panel_color")) != self._theme:
                self._render(self._view)
                changed = False
        if not self._closing:
            self.refresh(rows=changed)
        self._timer = self.root.after(self.REFRESH_MS, self._tick)

    def _schedule_focus_check(self):
        """After focus leaves, check shortly whether another window took over."""
        if self.window is None or self._closing:
            return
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

        # Tk also emits FocusOut when focus moves from the toplevel to
        # its own canvas. If foreground activation was denied, only dismiss
        # once focus has actually left the panel.
        focus = self.root.focus_get()
        local = (self.window, self._canvas)
        if self._dropdown:
            local += (self._dropdown.window, self._dropdown.canvas)
        if self._had_focus or focus not in local:
            self._dismissed = time.monotonic()
            self.hide()
            return False

        return True

    def _navigate(self, event):
        if self._closing or not self._targets or self._dropdown:
            return "break"
        if event.keysym in ("Return", "space"):
            if self._hovered is not None and self._frame is None:
                self._targets[self._hovered].click()
        else:
            reverse = event.keysym == "Up" or (event.keysym == "Tab" and event.state & 1)
            index = self._hovered
            if index is None:
                index = 0 if reverse else -1
            self._set_hover((index + (-1 if reverse else 1)) % len(self._targets))
        return "break"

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
            self._show_state(index, 2 if index == self._pressed else 1)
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

        self._show_state(pressed, 1 if self._hovered == pressed else 0)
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
        area = flyout._place.area
        margin = px(Flyout.SCREEN_MARGIN)
        x = row[2] - width
        y = row[1] - padding - index * row_height
        y = min(max(y, area[1] + margin), area[3] - height - margin)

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
        self._selected = index
        for key in ("Up", "Down", "Return", "space"):
            window.bind(f"<{key}>", self._navigate)
        window.bind("<FocusOut>", lambda e: flyout._schedule_focus_check())

        window.geometry(f"{width}x{height}+{x}+{y}")
        window.update_idletasks()
        self.hwnd = int(window.wm_frame(), 16)
        shadow.cut_corners(self.hwnd, width, height, flyout._scale)
        window.deiconify()
        user32.SetForegroundWindow(self.hwnd)
        canvas.focus_force()
        self._shadow = shadow.Shadow()
        self._shadow.draw((x, y, width, height), flyout._scale, theme.background, theme.border,
                          theme.shadow)
        self._shadow.show(area, self.hwnd)

    def close(self):
        self._shadow.close()
        self.window.destroy()

    def _navigate(self, event):
        if event.keysym in ("Return", "space"):
            self.on_choose(self._rows[self._selected][3])
        else:
            delta = -1 if event.keysym == "Up" else 1
            self._selected = (self._selected + delta) % len(self._rows)
            self._highlight(self._selected)
        return "break"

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
