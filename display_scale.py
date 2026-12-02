"""Display scale (Settings > System > Display > Scale), straight through Windows.

Windows keeps each display's scale as a number of steps away from the scale
it recommends for that display. DisplayConfigGetDeviceInfo and
DisplayConfigSetDeviceInfo read and set those steps: the same calls the
Settings app makes (and the DisplayConfig PowerShell module that TFR used
before). Their two request types, -3 and -4, are not documented, but Windows
has kept them since Windows 10.

No PowerShell and no module to install: a click changes the scale right away.
"""

import ctypes
import logging
from ctypes import wintypes
from dataclasses import dataclass, field


log = logging.getLogger("TFR")


# The scales Windows offers, in order. A display offers the ones from 100% up
# to a maximum that depends on its size and resolution.
SCALES = (100, 125, 150, 175, 200, 225, 250, 300, 350, 400, 450, 500)


class DisplayScaleError(Exception):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details


# =========================
# Windows API
# =========================

QDC_ONLY_ACTIVE_PATHS = 2
ERROR_SUCCESS = 0
ERROR_INSUFFICIENT_BUFFER = 122

MODE_INFO_TYPE_SOURCE = 1
GET_TARGET_NAME = 2
GET_DPI_SCALE = -3
SET_DPI_SCALE = -4

# Output technologies of a laptop's own screen
BUILT_IN_OUTPUTS = (0x80000000, 11, 13)  # Internal, embedded DisplayPort, embedded UDI


class LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class PATH_SOURCE_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
        ("modeInfoIdx", ctypes.c_uint32),
        ("statusFlags", ctypes.c_uint32),
    ]


class RATIONAL(ctypes.Structure):
    _fields_ = [("Numerator", ctypes.c_uint32), ("Denominator", ctypes.c_uint32)]


class PATH_TARGET_INFO(ctypes.Structure):
    _fields_ = [
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
        ("modeInfoIdx", ctypes.c_uint32),
        ("outputTechnology", ctypes.c_uint32),
        ("rotation", ctypes.c_uint32),
        ("scaling", ctypes.c_uint32),
        ("refreshRate", RATIONAL),
        ("scanLineOrdering", ctypes.c_uint32),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", ctypes.c_uint32),
    ]


class PATH_INFO(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", PATH_SOURCE_INFO),
        ("targetInfo", PATH_TARGET_INFO),
        ("flags", ctypes.c_uint32),
    ]


class SOURCE_MODE(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_uint32),
        ("height", ctypes.c_uint32),
        ("pixelFormat", ctypes.c_uint32),
        ("position", wintypes.POINTL),
    ]


class _ModeData(ctypes.Union):
    # The largest member (a target's video signal) is 48 bytes, 8-byte aligned
    _fields_ = [("sourceMode", SOURCE_MODE), ("_size", ctypes.c_uint64 * 6)]


class MODE_INFO(ctypes.Structure):
    _fields_ = [
        ("infoType", ctypes.c_uint32),
        ("id", ctypes.c_uint32),
        ("adapterId", LUID),
        ("data", _ModeData),
    ]


class HEADER(ctypes.Structure):     # DISPLAYCONFIG_DEVICE_INFO_HEADER
    _fields_ = [
        ("type", ctypes.c_int32),
        ("size", ctypes.c_uint32),
        ("adapterId", LUID),
        ("id", ctypes.c_uint32),
    ]


class TARGET_NAME(ctypes.Structure):
    _fields_ = [
        ("header", HEADER),
        ("flags", ctypes.c_uint32),
        ("outputTechnology", ctypes.c_uint32),
        ("edidManufactureId", ctypes.c_uint16),
        ("edidProductCodeId", ctypes.c_uint16),
        ("connectorInstance", ctypes.c_uint32),
        ("monitorFriendlyDeviceName", ctypes.c_wchar * 64),
        ("monitorDevicePath", ctypes.c_wchar * 128),
    ]


class GET_DPI(ctypes.Structure):
    """Steps from the recommended scale: the lowest offered, the current one, the highest."""
    _fields_ = [
        ("header", HEADER),
        ("minScaleRel", ctypes.c_int32),
        ("curScaleRel", ctypes.c_int32),
        ("maxScaleRel", ctypes.c_int32),
    ]


class SET_DPI(ctypes.Structure):
    _fields_ = [("header", HEADER), ("scaleRel", ctypes.c_int32)]


# Own library handle, so these declarations do not clash with other modules'
user32 = ctypes.WinDLL("user32")
user32.GetDisplayConfigBufferSizes.argtypes = (
    ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32))
user32.GetDisplayConfigBufferSizes.restype = wintypes.LONG
user32.QueryDisplayConfig.argtypes = (
    ctypes.c_uint32,
    ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(PATH_INFO),
    ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(MODE_INFO),
    ctypes.c_void_p)
user32.QueryDisplayConfig.restype = wintypes.LONG
user32.DisplayConfigGetDeviceInfo.argtypes = (ctypes.POINTER(HEADER),)
user32.DisplayConfigGetDeviceInfo.restype = wintypes.LONG
user32.DisplayConfigSetDeviceInfo.argtypes = (ctypes.POINTER(HEADER),)
user32.DisplayConfigSetDeviceInfo.restype = wintypes.LONG


def _header(request, size, adapter, device_id):
    return HEADER(type=request, size=size, adapterId=adapter, id=device_id)


def _get(info, request, adapter, device_id):
    info.header = _header(request, ctypes.sizeof(info), adapter, device_id)
    error = user32.DisplayConfigGetDeviceInfo(ctypes.byref(info.header))
    if error != ERROR_SUCCESS:
        raise DisplayScaleError("Could not read the display settings",
                                f"DisplayConfigGetDeviceInfo({request}) error {error}")
    return info


def _active_paths():
    """The displays that are on now: (paths, modes)."""
    for _attempt in range(3):  # The setup can change between the two calls
        path_count, mode_count = ctypes.c_uint32(), ctypes.c_uint32()
        error = user32.GetDisplayConfigBufferSizes(
            QDC_ONLY_ACTIVE_PATHS, ctypes.byref(path_count), ctypes.byref(mode_count))
        if error != ERROR_SUCCESS:
            break

        paths = (PATH_INFO * path_count.value)()
        modes = (MODE_INFO * mode_count.value)()
        error = user32.QueryDisplayConfig(
            QDC_ONLY_ACTIVE_PATHS, ctypes.byref(path_count), paths,
            ctypes.byref(mode_count), modes, None)
        if error == ERROR_SUCCESS:
            return paths[:path_count.value], modes[:mode_count.value]
        if error != ERROR_INSUFFICIENT_BUFFER:
            break

    raise DisplayScaleError("Could not read the display settings",
                            f"QueryDisplayConfig error {error}")


# =========================
# Displays
# =========================

@dataclass(frozen=True)
class Display:
    path: str               # Windows' ID for the monitor; it stays the same between sign-ins
    name: str               # E.g. "Built-in display", "DELL U2720Q"
    primary: bool           # The main display (the taskbar's, at the top left of the desktop)
    built_in: bool          # A laptop's own screen
    current: int            # Scale now, in percent
    recommended: int
    allowed: tuple          # Scales that can be chosen, in percent
    _source: tuple = field(repr=False, compare=False, default=None)  # (adapter LUID, source id)


def displays():
    """The displays that are on now, the main display first."""
    paths, modes = _active_paths()
    found = []

    for number, path in enumerate(paths, 1):
        source, target = path.sourceInfo, path.targetInfo

        name_info = _get(TARGET_NAME(), GET_TARGET_NAME, target.adapterId, target.id)
        built_in = name_info.outputTechnology in BUILT_IN_OUTPUTS
        name = ("Built-in display" if built_in
                else name_info.monitorFriendlyDeviceName or f"Display {number}")

        primary = False
        if source.modeInfoIdx < len(modes):
            mode = modes[source.modeInfoIdx]
            if mode.infoType == MODE_INFO_TYPE_SOURCE:
                position = mode.data.sourceMode.position
                primary = position.x == 0 and position.y == 0

        # The lowest step is always 100%, so the recommended scale is that many steps above it
        dpi = _get(GET_DPI(), GET_DPI_SCALE, source.adapterId, source.id)
        recommended = min(max(-dpi.minScaleRel, 0), len(SCALES) - 1)
        current = min(max(recommended + dpi.curScaleRel, 0), len(SCALES) - 1)
        highest = min(max(recommended + dpi.maxScaleRel, 0), len(SCALES) - 1)

        found.append(Display(
            path=name_info.monitorDevicePath,
            name=name,
            primary=primary,
            built_in=built_in,
            current=SCALES[current],
            recommended=SCALES[recommended],
            allowed=SCALES[:highest + 1],
            _source=((source.adapterId.LowPart, source.adapterId.HighPart), source.id),
        ))

    found.sort(key=lambda display: not display.primary)
    return found


def find(path):
    """The display with this path, or the main display if path is empty."""
    connected = displays()
    if not connected:
        raise DisplayScaleError("No display was found")
    if not path:
        return connected[0]

    for display in connected:
        if display.path.lower() == path.lower():
            return display
    raise DisplayScaleError("The display chosen in setup is not connected",
                            f"{path} is not among: {[d.name for d in connected]}")


def current_percent(path):
    """Scale of the chosen display now, or None if it cannot be read."""
    try:
        return find(path).current
    except DisplayScaleError:
        return None


def set_scale(display, percent):
    if percent not in display.allowed:
        raise DisplayScaleError(
            f"{display.name} does not offer {percent}%",
            f"It offers {', '.join(f'{s}%' for s in display.allowed)}")

    (low, high), source_id = display._source
    steps = SCALES.index(percent) - SCALES.index(display.recommended)
    request = SET_DPI(header=_header(SET_DPI_SCALE, ctypes.sizeof(SET_DPI),
                                     LUID(low, high), source_id),
                      scaleRel=steps)
    error = user32.DisplayConfigSetDeviceInfo(ctypes.byref(request.header))
    if error != ERROR_SUCCESS:
        raise DisplayScaleError("Could not change the display scale",
                                f"DisplayConfigSetDeviceInfo error {error}")


def toggle(path, scales):
    """Switch the chosen display from the first scale to the second, and from
    any other scale back to the first. Returns (display, before, after)."""
    first, second = scales
    display = find(path)
    target = second if display.current == first else first
    set_scale(display, target)
    return display, display.current, target
