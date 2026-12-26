"""The flyout's shadow and rounded edge, and its slide in and out.

Windows' rounded corners for a borderless window come with a broad
window shadow of their own that cannot be turned off, and tkinter cannot draw
see-through pixels. So TFR draws the edge and the shadow itself, in a window of
its own right under the flyout: a "layered" window, whose pixels can be partly
see-through, and which lets every click through to what is under it. The
flyout itself is cut to the inside of its rounded corners (cut_corners).

While the flyout slides in or out, this window also shows a picture of it, cut
off at the taskbar's edge: the flyout seems to come out from behind the
taskbar. The real flyout stays hidden (cloaked) during the slide and takes
over at its end, so the slide never waits for tkinter to draw.

The reference recording shows no broad shadow or resolvable slide on
Quick Settings. Keep a short transition when Windows animations are on.
"""

import ctypes
import functools
import math
from ctypes import wintypes

from PIL import Image, ImageChops, ImageDraw, ImageFilter


# =========================
# Windows API
# =========================

# Own library handles, so these declarations do not clash with other modules'
user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32")
dwmapi = ctypes.WinDLL("dwmapi")
kernel32 = ctypes.WinDLL("kernel32")

WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020   # Clicks go through to the window below
WS_EX_TOOLWINDOW = 0x00000080    # No taskbar button, not in Alt+Tab
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOPMOST = 0x00000008
SW_HIDE = 0
SW_SHOWNOACTIVATE = 4
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
ULW_ALPHA = 0x2
AC_SRC_ALPHA = 0x1
SRCCOPY = 0x00CC0020
DWMWA_CLOAK = 13
SPI_GETCLIENTAREAANIMATION = 0x1042
RGN_OR = 2


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


user32.CreateWindowExW.argtypes = (
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = (wintypes.HWND,)
user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
user32.SetWindowPos.argtypes = (
    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.UINT)
user32.UpdateLayeredWindow.argtypes = (
    wintypes.HWND, wintypes.HDC, ctypes.POINTER(wintypes.POINT), ctypes.POINTER(wintypes.SIZE),
    wintypes.HDC, ctypes.POINTER(wintypes.POINT), wintypes.COLORREF,
    ctypes.POINTER(BLENDFUNCTION), wintypes.DWORD)
user32.GetDC.argtypes = (wintypes.HWND,)
user32.GetDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = (wintypes.HWND, wintypes.HDC)
gdi32.BitBlt.argtypes = (
    wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HDC, ctypes.c_int, ctypes.c_int, wintypes.DWORD)
user32.SetWindowRgn.argtypes = (wintypes.HWND, wintypes.HRGN, wintypes.BOOL)
user32.SystemParametersInfoW.argtypes = (wintypes.UINT, wintypes.UINT, ctypes.c_void_p, wintypes.UINT)
gdi32.CreateCompatibleDC.argtypes = (wintypes.HDC,)
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateDIBSection.argtypes = (
    wintypes.HDC, ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p),
    wintypes.HANDLE, wintypes.DWORD)
gdi32.CreateDIBSection.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = (wintypes.HDC, wintypes.HGDIOBJ)
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = (wintypes.HGDIOBJ,)
gdi32.DeleteDC.argtypes = (wintypes.HDC,)
gdi32.CreateRectRgn.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
gdi32.CreateRectRgn.restype = wintypes.HRGN
gdi32.CombineRgn.argtypes = (wintypes.HRGN, wintypes.HRGN, wintypes.HRGN, ctypes.c_int)
dwmapi.DwmSetWindowAttribute.argtypes = (
    wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD)
kernel32.GetModuleHandleW.argtypes = (wintypes.LPCWSTR,)
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


def animations_enabled():
    """Windows' "Animation effects" setting (Settings > Accessibility > Visual effects)."""
    enabled = wintypes.BOOL(True)
    user32.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, ctypes.byref(enabled), 0)
    return bool(enabled.value)


def cloak(hwnd, hidden):
    """Hide a window from the screen (or show it again). A cloaked window still
    draws itself, so it can be pictured, and can have the keyboard focus."""
    value = wintypes.BOOL(hidden)
    return dwmapi.DwmSetWindowAttribute(hwnd, DWMWA_CLOAK, ctypes.byref(value), ctypes.sizeof(value)) == 0


class _Bitmap:
    """A 32-bit picture in memory, that Windows can draw into and show."""

    def __init__(self, width, height):
        self.size = (width, height)
        self.dc = gdi32.CreateCompatibleDC(None)
        if not self.dc:
            raise MemoryError("Could not create a drawing context")
        header = BITMAPINFOHEADER(ctypes.sizeof(BITMAPINFOHEADER), width, -height, 1, 32)
        self.bits = ctypes.c_void_p()
        self._bitmap = gdi32.CreateDIBSection(
            self.dc, ctypes.byref(header), 0, ctypes.byref(self.bits), None, 0)
        if not self._bitmap:
            gdi32.DeleteDC(self.dc)
            raise MemoryError(f"Could not create a {width}x{height} bitmap")
        self._old = gdi32.SelectObject(self.dc, self._bitmap)

    def read(self):
        gdi32.GdiFlush()
        width, height = self.size
        return ctypes.string_at(self.bits, width * height * 4)

    def write(self, data):
        ctypes.memmove(self.bits, data, len(data))

    def close(self):
        gdi32.SelectObject(self.dc, self._old)
        gdi32.DeleteObject(self._bitmap)
        gdi32.DeleteDC(self.dc)


def picture(hwnd, width, height):
    """What a window shows now, as an RGB image (also while it is cloaked)."""
    bitmap = _Bitmap(width, height)
    try:
        # Read Tk's painted client surface directly. PrintWindow sometimes
        # returned success with an all-black image while the window was cloaked.
        dc = user32.GetDC(hwnd)
        if not dc:
            return None
        try:
            if not gdi32.BitBlt(bitmap.dc, 0, 0, width, height, dc, 0, 0, SRCCOPY):
                return None
        finally:
            user32.ReleaseDC(hwnd, dc)
        image = Image.frombytes("RGB", (width, height), bitmap.read(), "raw", "BGRX")
        # Both themes contain foreground and background in the interior.
        sample = image.crop((width // 10, 5, width * 9 // 10, height - 5))
        if all(hi - lo < 32 for lo, hi in sample.getextrema()):
            return None
        return image
    finally:
        bitmap.close()


# =========================
# Motion
# =========================

def cubic_bezier(x1, y1, x2, y2):
    """The easing curve CSS and XAML call cubic-bezier(x1, y1, x2, y2).

    Returns a function from time to progress, both from 0 to 1.
    """
    def point(s, a, b):
        return 3 * (1 - s) ** 2 * s * a + 3 * (1 - s) * s ** 2 * b + s ** 3

    def ease(t):
        # The curve's x grows with s: halve the range of s until x(s) = t
        low, high = 0.0, 1.0
        for _ in range(30):
            middle = (low + high) / 2
            if point(middle, x1, x2) < t:
                low = middle
            else:
                high = middle
        return point((low + high) / 2, y1, y2)

    return ease


OPEN_SECONDS = 0.150
CLOSE_SECONDS = 0.100
EASE_OUT = cubic_bezier(0, 0, 0, 1)    # Fast, then slows down to a stop
EASE_IN = cubic_bezier(1, 0, 1, 1)     # Starts slowly, then speeds away


# =========================
# Drawing
# =========================

# (opacity, blur, offset down) of each shadow layer, in logical pixels
SHADOW_LAYERS = ((0.08, 2.0, 1.0),)
CORNER_RADIUS = 8
SUPERSAMPLE = 4  # Rounded corners are drawn this much bigger, then scaled down smooth


def _edge_size(scale):
    """Corner radius and border width in real pixels."""
    return round(CORNER_RADIUS * scale), max(1, round(scale))


@functools.lru_cache(maxsize=2)
def _shapes(width, height, scale):
    """Smooth masks of the panel's outline and of its inside (within the border)."""
    radius, border = _edge_size(scale)
    k = SUPERSAMPLE

    def mask(inset, r):
        image = Image.new("L", (width * k, height * k), 0)
        ImageDraw.Draw(image).rounded_rectangle(
            (inset * k, inset * k, (width - inset) * k - 1, (height - inset) * k - 1),
            r * k, fill=255)
        return image.reduce(k)  # Averages each 4x4 block: partly covered pixels get partial values

    return mask(0, radius), mask(border, radius - border)


def cut_corners(hwnd, width, height, scale):
    """Cut a window to the inside of the panel's rounded edge.

    Only the pixels fully inside stay: the smooth edge itself is drawn by the
    Shadow window under it.
    """
    full = _shapes(width, height, scale)[1].point(lambda v: 255 if v == 255 else 0)
    radius = _edge_size(scale)[0]

    # Each row is one span. Only the rows of the corners differ from the
    # middle ones, which make one rectangle.
    rows = [*range(min(radius, height)), *range(max(height - radius, radius), height)]
    spans = [(y, y + 1, full.crop((0, y, width, y + 1)).getbbox()) for y in rows]
    if height > 2 * radius:
        spans.append((radius, height - radius, full.crop((0, radius, width, radius + 1)).getbbox()))

    region = gdi32.CreateRectRgn(0, 0, 0, 0)
    for top, bottom, box in spans:
        if box is not None:
            part = gdi32.CreateRectRgn(box[0], top, box[2], bottom)
            gdi32.CombineRgn(region, region, part, RGN_OR)
            gdi32.DeleteObject(part)

    if not user32.SetWindowRgn(hwnd, region, True):  # The window owns the region now
        gdi32.DeleteObject(region)


def _shadow(width, height, scale, strength):
    """The shadow around a width x height panel, as an alpha mask, and how far
    it reaches past the panel: (left, top, right, bottom)."""
    reach = [0, 0, 0, 0]
    for _opacity, blur, offset in SHADOW_LAYERS:
        spread = 3 * blur  # A blur fades out within 3 times its size
        reach = [max(reach[0], spread), max(reach[1], spread - offset),
                 max(reach[2], spread), max(reach[3], spread + offset)]
    left, top, right, bottom = (math.ceil(max(r, 0) * scale) for r in reach)
    size = (left + width + right, top + height + bottom)
    radius = round(CORNER_RADIUS * scale)

    # Layers stack: each lets through (1 - its opacity) of what is behind it
    clear = Image.new("L", size, 255)
    for opacity, blur, offset in SHADOW_LAYERS:
        layer = Image.new("L", size, 0)
        shift = round(offset * scale)
        ImageDraw.Draw(layer).rounded_rectangle(
            (left, top + shift, left + width - 1, top + shift + height - 1), radius,
            fill=round(255 * opacity * strength))
        layer = layer.filter(ImageFilter.GaussianBlur(blur * scale))
        clear = ImageChops.multiply(clear, ImageChops.invert(layer))

    return ImageChops.invert(clear), (left, top, right, bottom)


@functools.lru_cache(maxsize=1)
def _frame(width, height, scale, background, border, strength):
    """Keep only the most recent static frame. Never cache live RAM pixels."""
    outline, inside = _shapes(width, height, scale)
    alpha, (left, top, _, _) = _shadow(width, height, scale, strength)
    image = Image.new("RGBA", alpha.size)
    image.putalpha(alpha)
    for color, mask in ((border, outline), (background, inside)):
        layer = Image.new("RGBA", (width, height), color)
        layer.putalpha(mask)
        image.alpha_composite(layer, (left, top))
    return image, inside.point(lambda v: 255 if v == 255 else 0), left, top


class Shadow:
    """A see-through window right under a panel (a tkinter window cut with
    cut_corners): it draws the panel's smooth rounded edge, its border and its
    shadow. While the panel slides, it draws the whole panel."""

    def __init__(self):
        self.hwnd = user32.CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE | WS_EX_TOPMOST,
            "Static", None, WS_POPUP, 0, 0, 0, 0, None, None,
            kernel32.GetModuleHandleW(None), None)
        if not self.hwnd:
            raise ctypes.WinError(ctypes.get_last_error())
        self._bitmap = None
        self._origin = (0, 0)   # Where the drawing's top-left corner belongs on the screen
        self._shown = False

    def draw(self, rect, scale, background, border, strength=1.0, picture=None):
        """Draw the shadow and edge for a panel at rect (x, y, width, height on
        the screen). Not shown until show().

        background, border: the panel's colors ("#RRGGBB"). strength: of the
        shadow (1 = as in Windows' dark mode). picture: an RGB image of what the
        panel shows, drawn inside its edge (for sliding it); without it, the
        inside is plain background, hidden under the panel itself.
        """
        x, y, width, height = rect
        image, mask, left, top = _frame(width, height, scale, background, border, strength)
        if picture is not None:
            image = image.copy()
            image.paste(picture, (left, top), mask)

        # Windows wants the colors already multiplied by their alpha
        data = image.convert("RGBa").tobytes("raw", "BGRa")
        if self._bitmap is None or self._bitmap.size != image.size:
            if self._bitmap is not None:
                self._bitmap.close()
                self._bitmap = None
            self._bitmap = _Bitmap(*image.size)
        self._bitmap.write(data)
        self._origin = (x - left, y - top)

    def show(self, clip, below=None, offset=(0, 0)):
        """Put the drawing on the screen, moved by offset (dx, dy) and cut to
        clip (left, top, right, bottom): what lies outside it is not drawn.
        below: the window to stay right under."""
        width, height = self._bitmap.size
        x0, y0 = self._origin[0] + offset[0], self._origin[1] + offset[1]
        left, top = max(x0, clip[0]), max(y0, clip[1])
        right, bottom = min(x0 + width, clip[2]), min(y0 + height, clip[3])

        if right <= left or bottom <= top:   # All of it outside the clip
            if self._shown:
                user32.ShowWindow(self.hwnd, SW_HIDE)
                self._shown = False
            return

        blend = BLENDFUNCTION(0, 0, 255, AC_SRC_ALPHA)
        if not user32.UpdateLayeredWindow(
            self.hwnd, None, ctypes.byref(wintypes.POINT(left, top)),
            ctypes.byref(wintypes.SIZE(right - left, bottom - top)), self._bitmap.dc,
            ctypes.byref(wintypes.POINT(left - x0, top - y0)), 0, ctypes.byref(blend), ULW_ALPHA):
            raise ctypes.WinError(ctypes.get_last_error())

        if below is not None:
            user32.SetWindowPos(self.hwnd, below, 0, 0, 0, 0,
                                SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        if not self._shown:
            user32.ShowWindow(self.hwnd, SW_SHOWNOACTIVATE)
            self._shown = True

    def close(self):
        user32.DestroyWindow(self.hwnd)
        if self._bitmap is not None:
            self._bitmap.close()
            self._bitmap = None
