"""Windows tray adapter for pinned pystray. Its HWND owns the RAM timer."""

import ctypes
import functools
import logging
import struct
import time
from ctypes import wintypes

import pystray
from PIL import Image, ImageDraw, ImageFont

log = logging.getLogger("TFR")

WHITE = (255, 255, 255)
BLACK = (0, 0, 0)

# The tray number: in the taskbar clock's font, Segoe UI Variable (Segoe UI on
# Windows 10), at the clock's size (12 px at 100%), and level with the text of
# the language button (ENG)
ICON_FONT = "SegUIVar.ttf"
ICON_FONT_FALLBACK = "segoeui.ttf"
ICON_FONT_SIZE = 0.75       # Of the icon size
ICON_TEXT_MIDDLE = 0.54     # Height of the number's middle in the icon


class _MemoryStatus(ctypes.Structure):
    # MEMORYSTATUSEX. dwMemoryLoad is rounded differently from TFR's display.
    _fields_ = [
        ("length", wintypes.DWORD), ("load", wintypes.DWORD),
        ("total", ctypes.c_uint64), ("available", ctypes.c_uint64),
        ("_unused", ctypes.c_uint64 * 5),
    ]


_memory_status = ctypes.WinDLL("kernel32", use_last_error=True).GlobalMemoryStatusEx
_memory_status.argtypes = (ctypes.POINTER(_MemoryStatus),)
_memory_status.restype = wintypes.BOOL


def _physical_memory():
    # Separate buffers for the tray thread and the UI thread.
    status = _MemoryStatus(ctypes.sizeof(_MemoryStatus))
    if _memory_status(ctypes.byref(status)) and status.total and status.available <= status.total:
        return status.total, status.available

    # Keep the previous implementation as a fallback on unexpected API errors.
    import psutil
    memory = psutil.virtual_memory()
    return memory.total, memory.available


def _percent(total, available):
    # Match psutil's one decimal place followed by the tray's integer rounding.
    return round(round((total - available) / total * 100, 1))


def read_ram_percent():
    return _percent(*_physical_memory())


def read_memory():
    """(percent used, GB used, GB total), from one Windows snapshot."""
    total, available = _physical_memory()
    return _percent(total, available), (total - available) / 2**30, total / 2**30


# =========================
# Create tray icon image
# =========================

SM_CXSMICON = 49

user32 = ctypes.WinDLL("user32", use_last_error=True)
wts = ctypes.WinDLL("wtsapi32", use_last_error=True)
wts.WTSRegisterSessionNotification.argtypes = (wintypes.HWND, wintypes.DWORD)
wts.WTSUnRegisterSessionNotification.argtypes = (wintypes.HWND,)
user32.KillTimer.argtypes = (wintypes.HWND, ctypes.c_size_t)
user32.SetTimer.argtypes = (wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p)
user32.SetTimer.restype = ctypes.c_size_t
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
user32.FindWindowW.restype = wintypes.HWND
user32.GetDpiForWindow.argtypes = (wintypes.HWND,)
user32.GetSystemMetricsForDpi.argtypes = (ctypes.c_int, wintypes.UINT)
user32.CreateIconFromResourceEx.argtypes = (
    ctypes.c_char_p, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, wintypes.UINT)
user32.CreateIconFromResourceEx.restype = wintypes.HICON

# Windows draws the clock's text in linear light, which makes light text on a
# dark taskbar look fuller than plain blending does. This gives the white
# number's soft edges the same weight. (Dark text is left as it is.)
LIGHT_TEXT_EDGES = [round(255 * (v / 255) ** (1 / 2.2)) for v in range(256)]


def tray_icon_size():
    """The size Windows shows tray icons at now: 16 pixels at 100%, 36 at 225%."""
    taskbar = user32.FindWindowW("Shell_TrayWnd", None)
    dpi = (user32.GetDpiForWindow(taskbar) if taskbar else 0) or user32.GetDpiForSystem()
    return user32.GetSystemMetricsForDpi(SM_CXSMICON, dpi) or 16


@functools.lru_cache(maxsize=8)
def get_font(size):
    """The icon font at a pixel size, loaded once instead of on every redraw."""
    try:
        font = ImageFont.truetype(ICON_FONT, size)
        font.set_variation_by_axes([400, 10.5])  # Regular weight, for text sizes
        return font
    except (OSError, ValueError):
        pass
    try:
        return ImageFont.truetype(ICON_FONT_FALLBACK, size)
    except OSError:
        log.warning("Font %s not found, using Pillow's built-in font", ICON_FONT_FALLBACK)
        return ImageFont.load_default(size)


def create_icon(usage_percentage, color, size):
    """The tray icon: the number, drawn at the exact size Windows shows it at.

    Drawn bigger and shrunk by Windows, the number would blur and look grayer
    than the taskbar's own text.
    """
    text = str(usage_percentage)
    font_size = round(size * ICON_FONT_SIZE)
    measure = ImageDraw.Draw(Image.new("L", (1, 1)))
    left, top, right, bottom = measure.textbbox((0, 0), text, font=get_font(font_size))
    if right - left > size:     # "100": smaller, to fit
        font_size = font_size * size // (right - left)
        left, top, right, bottom = measure.textbbox((0, 0), text, font=get_font(font_size))

    coverage = Image.new("L", (size, size), 0)
    ImageDraw.Draw(coverage).text(
        (round(size / 2 - (left + right) / 2), round(size * ICON_TEXT_MIDDLE - (top + bottom) / 2)),
        text, font=get_font(font_size), fill=255)
    if color == WHITE:
        coverage = coverage.point(LIGHT_TEXT_EDGES)

    image = Image.new("RGBA", (size, size), color + (0,))
    image.putalpha(coverage)
    return image


def icon_handle(image):
    """A Windows icon of an image, at the image's own size."""
    # A 32-bit icon resource uses a bottom-up DIB followed by a DWORD-aligned
    # 1-bit AND mask. Alpha provides transparency. No PNG encoder is needed.
    width, height = image.size
    pixels = image.tobytes("raw", "BGRA", 0, -1)
    header = struct.pack("<IiiHHIIiiII", 40, width, height * 2, 1, 32,
                         0, len(pixels), 0, 0, 0, 0)
    mask = bytes(((width + 31) // 32) * 4 * height)
    data = header + pixels + mask
    handle = user32.CreateIconFromResourceEx(
        data, len(data), True, 0x00030000, image.width, image.height, 0)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle


class TrayIcon(pystray.Icon):
    """pystray's tray icon, loaded at the size it is drawn at.

    pystray saves the image as an .ico file in its standard sizes (36 x 36, the
    size at 225%, is not one of them) and loads the large icon size from it, so
    Windows would scale the number twice and blur it. This loads the image as
    it is, from memory. (_assert_icon_handle and _icon_handle are pystray's
    own, in the version pinned in requirements.txt.)
    """

    WM_REFRESH = 0x8001  # WM_APP + 1
    WM_MENU = 0x8002
    WM_TIMER = 0x0113
    WM_WTSSESSION_CHANGE = 0x02B1

    def __init__(self, app):
        self.app = app
        self._registered = False
        self._paused = False
        self._interval = round(app.config["refresh_interval_seconds"] * 1000)
        self._restore_attempts = 3
        usage = read_ram_percent()
        self.shown = usage, app.text_color, tray_icon_size()
        self.next_style_check = time.monotonic() + 30
        self.last_error = None
        super().__init__("RAM Display", create_icon(*self.shown),
                         f"RAM Usage: {usage}%", app._build_menu())
        self._message_handlers[self.WM_TIMER] = self._on_timer
        self._message_handlers[self.WM_MENU] = self._menu_changed
        self._message_handlers[self.WM_WTSSESSION_CHANGE] = self._session_changed
        # WM_SETTINGCHANGE, WM_THEMECHANGED, WM_DPICHANGED, WM_POWERBROADCAST
        for message in (self.WM_REFRESH, 0x001A, 0x031A, 0x02E0, 0x0218):
            self._message_handlers[message] = self._invalidate

    def _mainloop(self):
        # The tray HWND owns this timer. Destroying the HWND also kills it.
        if not user32.SetTimer(self._hwnd, 1, self._interval, None):
            raise ctypes.WinError(ctypes.get_last_error())
        self._registered = bool(wts.WTSRegisterSessionNotification(self._hwnd, 0))
        if not self._registered:
            log.warning("Session notifications unavailable: %s", ctypes.get_last_error())
        try:
            if self.app.stopping:
                self.stop()
            super()._mainloop()
        finally:
            # pystray releases the HICON in __del__, but the app and its menu
            # callbacks can keep each other alive after the tray window exits.
            self._release_icon()
            self._hwnd = None

    def _on_stop(self, wparam, lparam):
        if self._registered:
            wts.WTSUnRegisterSessionNotification(self._hwnd)
            self._registered = False
        if not self._paused:
            user32.KillTimer(self._hwnd, 1)
        super()._on_stop(wparam, lparam)

    def _on_timer(self, timer, timestamp):
        # KillTimer can leave an already queued WM_TIMER behind.
        if not self._paused:
            self._sample(timer, timestamp)

    def _resume(self):
        if self._paused:
            if not user32.SetTimer(self._hwnd, 1, self._interval, None):
                log.error("Could not resume tray updates: %s", ctypes.get_last_error())
                return
            self._paused = False
        self.refresh()

    def _session_changed(self, event, session):
        # Only stop the tray timer. WinRT and the exit listener remain active.
        if event in (2, 4, 7):  # console/remote disconnect or lock
            if not self._paused:
                self._paused = bool(user32.KillTimer(self._hwnd, 1))
            self.app.dismiss_panel()
        elif event in (1, 3, 8):  # console/remote connect or unlock
            self._resume()

    def __call__(self):
        # pystray rebuilds the entire right-click menu after a default action.
        # Toggling the panel cannot change it. Visibility edits post WM_MENU.
        if self._paused:
            self._resume()
        self.menu(self)

    def request_menu(self):
        if self._hwnd:
            user32.PostMessageW(self._hwnd, self.WM_MENU, 0, 0)

    def _menu_changed(self, wparam, lparam):
        self.update_menu()

    def refresh(self):
        if self._hwnd:
            user32.PostMessageW(self._hwnd, self.WM_REFRESH, 0, 0)

    def _invalidate(self, wparam, lparam):
        self.app.environment_changed()
        self.next_style_check = 0
        if not self._paused:
            self._sample(1, 0)
        return 1

    def _on_display_change(self, wparam, lparam):
        # Keep the existing icon in its slot. The sample redraws at the new DPI.
        self.refresh()

    def _on_taskbarcreated(self, wparam, lparam):
        # Explorer can broadcast before the tray is ready. Check on the next
        # few existing RAM samples, without creating a retry timer.
        self._restore_attempts = 3
        try:
            super()._on_taskbarcreated(wparam, lparam)
        finally:
            self.refresh()

    def _sample(self, timer, _):
        if timer != 1 or not self.visible:
            return
        try:
            if self._restore_attempts:
                self._restore_attempts -= 1
                if self.app.tray_icon_rect() is not None:
                    self._restore_attempts = 0
                else:
                    self._show()
                    if not self._restore_attempts:
                        log.warning("Explorer tray position still unavailable after recreation")
            _, color, size = self.shown
            now = time.monotonic()
            if now >= self.next_style_check:
                color, size = self.app.text_color, tray_icon_size()
                self.next_style_check = now + 30  # Recover from missed broadcasts
            state = read_ram_percent(), color, size
            if state != self.shown:
                self.icon = create_icon(*state)
                self.title = f"RAM Usage: {state[0]}%"
                self.shown = state
            self.last_error = None
        except Exception as e:
            self.next_style_check = 0
            if repr(e) != self.last_error:
                log.exception("Could not update the tray icon")
                self.last_error = repr(e)

    def _assert_icon_handle(self):
        if not self._icon_handle:
            self._icon_handle = icon_handle(self.icon)
