"""The files selected in File Explorer (or on the desktop), asked from the shell itself.

The clipboard and keyboard are never used. Opening TFR's panel takes focus from
Explorer but leaves its selection as it was, so the window that was used last is
the first one in Windows' front-to-back order.
"""

import contextlib
import ctypes
from ctypes import POINTER, byref, c_void_p, wintypes

from app_identity import (
    CLSCTX_INPROC_SERVER, COINIT_APARTMENTTHREADED, GUID, _method, _query, _release, ole32)

CLSCTX_LOCAL_SERVER = 4

CLSID_SHELL_WINDOWS = "{9BA05972-F6A8-11CF-A442-00A0C90A8F39}"
IID_SHELL_WINDOWS = "{85CB6900-4D95-11CF-960C-0080C7F4EE85}"
IID_SERVICE_PROVIDER = "{6D5140C1-7436-11CE-8034-00AA006009FA}"
SID_TOP_LEVEL_BROWSER = "{4C96BE40-915C-11CF-99D3-00AA004AE837}"
IID_SHELL_BROWSER = "{000214E2-0000-0000-C000-000000000046}"
IID_FOLDER_VIEW = "{CDE725B0-CCC9-4519-917E-325D72FAB4CE}"
IID_SHELL_ITEM_ARRAY = "{B63EA76D-1F85-456F-A19C-48159EFA858B}"

VT_I4 = 3
SWC_DESKTOP = 8
SWFO_NEEDDISPATCH = 1
SVGIO_SELECTION = 1
SIGDN_FILESYSPATH = 0x80058000
GA_ROOT = 2

# Own library handle, so these declarations do not clash with other modules'
user32 = ctypes.WinDLL("user32")
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
user32.EnumWindows.argtypes = (WNDENUMPROC, wintypes.LPARAM)
user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.IsIconic.argtypes = (wintypes.HWND,)
user32.GetAncestor.argtypes = (wintypes.HWND, wintypes.UINT)
user32.GetAncestor.restype = wintypes.HWND
user32.FindWindowExW.argtypes = (
    wintypes.HWND, wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR)
user32.FindWindowExW.restype = wintypes.HWND

_free = ctypes.WinDLL("ole32").CoTaskMemFree
_free.argtypes = (c_void_p,)
_free.restype = None


class VARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.USHORT),
        ("reserved", wintypes.WORD * 3),
        ("value", ctypes.c_longlong),
        ("padding", c_void_p),
    ]


@contextlib.contextmanager
def _owned(interface):
    """Release a COM interface when done with it."""
    try:
        yield interface
    finally:
        _release(interface)


def _explorer_windows():
    """File Explorer windows that are not minimized, the last used first."""
    found = []

    def visit(hwnd, _):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if (name.value == "CabinetWClass" and user32.IsWindowVisible(hwnd)
                and not user32.IsIconic(hwnd)):
            found.append(hwnd)
        return True

    user32.EnumWindows(WNDENUMPROC(visit), 0)
    return found


def _browser(dispatch):
    """The IShellBrowser of an item of IShellWindows."""
    with _owned(_query(dispatch, IID_SERVICE_PROVIDER)) as provider:
        browser = c_void_p()
        _method(provider, 3, POINTER(GUID), POINTER(GUID), POINTER(c_void_p))(
            byref(GUID.parse(SID_TOP_LEVEL_BROWSER)), byref(GUID.parse(IID_SHELL_BROWSER)),
            byref(browser))
        return browser


def _selection(browser):
    """Paths of the selected items in a browser's current folder."""
    view = c_void_p()
    _method(browser, 15, POINTER(c_void_p))(byref(view))    # QueryActiveShellView
    paths = []
    with _owned(view), _owned(_query(view, IID_FOLDER_VIEW)) as folder:
        items = c_void_p()
        try:
            _method(folder, 8, wintypes.UINT, POINTER(GUID), POINTER(c_void_p))(    # Items
                SVGIO_SELECTION, byref(GUID.parse(IID_SHELL_ITEM_ARRAY)), byref(items))
        except OSError:
            return paths    # Explorer reports an empty selection as an error
        with _owned(items):
            count = wintypes.DWORD()
            _method(items, 7, POINTER(wintypes.DWORD))(byref(count))
            for index in range(count.value):
                item, text = c_void_p(), c_void_p()
                _method(items, 8, wintypes.DWORD, POINTER(c_void_p))(index, byref(item))
                with _owned(item):
                    try:
                        _method(item, 5, wintypes.DWORD, POINTER(c_void_p))(
                            SIGDN_FILESYSPATH, byref(text))
                    except OSError:
                        continue    # Not a file, e.g. This PC
                    paths.append(ctypes.wstring_at(text.value))
                    _free(text)
    return paths


def _tab_selection(windows, hwnd):
    """The selection in the open tab of an Explorer window."""
    # Every tab is an item of its own. The open tab's window is the first child.
    active = user32.FindWindowExW(hwnd, None, "ShellTabWindowClass", None)
    count = ctypes.c_long()
    _method(windows, 7, POINTER(ctypes.c_long))(byref(count))
    for index in range(count.value):
        dispatch = c_void_p()
        try:
            _method(windows, 8, VARIANT, POINTER(c_void_p))(
                VARIANT(vt=VT_I4, value=index), byref(dispatch))
            if not dispatch:
                continue
            with _owned(dispatch), _owned(_browser(dispatch)) as browser:
                tab = wintypes.HWND()
                _method(browser, 3, POINTER(wintypes.HWND))(byref(tab))
                if (tab.value == active if active
                        else user32.GetAncestor(tab, GA_ROOT) == hwnd):
                    return _selection(browser)
        except OSError:
            continue    # A window that is closing, or not a folder
    return []


def _desktop_selection(windows):
    empty, hwnd, dispatch = VARIANT(), ctypes.c_long(), c_void_p()
    _method(windows, 15, POINTER(VARIANT), POINTER(VARIANT), ctypes.c_int,    # FindWindowSW
            POINTER(ctypes.c_long), ctypes.c_int, POINTER(c_void_p))(
        byref(empty), byref(empty), SWC_DESKTOP, byref(hwnd), SWFO_NEEDDISPATCH, byref(dispatch))
    if not dispatch:
        return []
    with _owned(dispatch), _owned(_browser(dispatch)) as browser:
        return _selection(browser)


def selected_files(extension):
    """Selected files with this extension, from the last used window that has any.

    The desktop comes last. Call it on a worker thread: it starts COM there and
    waits for Explorer to answer.
    """
    def matching(paths):
        return [path for path in paths if path.lower().endswith(extension)]

    ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    try:
        windows = c_void_p()
        ole32.CoCreateInstance(
            byref(GUID.parse(CLSID_SHELL_WINDOWS)), None,
            CLSCTX_INPROC_SERVER | CLSCTX_LOCAL_SERVER,
            byref(GUID.parse(IID_SHELL_WINDOWS)), byref(windows))
        with _owned(windows):
            for hwnd in _explorer_windows():
                files = matching(_tab_selection(windows, hwnd))
                if files:
                    return files
            return matching(_desktop_selection(windows))
    finally:
        ole32.CoUninitialize()
