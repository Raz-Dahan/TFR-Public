"""TFR's identity in Windows: the name and icon at the top of its notifications.

Windows takes them from a Start menu shortcut that carries the same
AppUserModelID as the running process. Without one, Windows shows the raw ID
and no icon (or, with no ID at all, an old snapshot of the tray icon).
"""

import ctypes
import logging
import os
import threading
import uuid
from ctypes import POINTER, byref, c_void_p, wintypes

log = logging.getLogger("TFR")
APP_ID = "RazDahan.TFR"


# =========================
# COM plumbing (just enough for one shortcut)
# =========================

class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def parse(cls, text):
        guid = cls()
        ctypes.memmove(byref(guid), uuid.UUID(text).bytes_le, ctypes.sizeof(guid))
        return guid


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [
        ("vt", wintypes.USHORT),
        ("reserved1", wintypes.WORD),
        ("reserved2", wintypes.WORD),
        ("reserved3", wintypes.WORD),
        ("value", c_void_p),
        ("padding", c_void_p),
    ]


CLSID_SHELL_LINK = "{00021401-0000-0000-C000-000000000046}"
IID_SHELL_LINK_W = "{000214F9-0000-0000-C000-000000000046}"
IID_PERSIST_FILE = "{0000010B-0000-0000-C000-000000000046}"
IID_PROPERTY_STORE = "{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}"
PKEY_APP_USER_MODEL_ID = ("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}", 5)
VT_LPWSTR = 31
CLSCTX_INPROC_SERVER = 1
COINIT_APARTMENTTHREADED = 2

ole32 = ctypes.WinDLL("ole32")
ole32.CoInitializeEx.argtypes = (c_void_p, wintypes.DWORD)
ole32.CoInitializeEx.restype = ctypes.HRESULT
ole32.CoUninitialize.argtypes = ()
ole32.CoCreateInstance.argtypes = (
    POINTER(GUID), c_void_p, wintypes.DWORD, POINTER(GUID), POINTER(c_void_p))
ole32.CoCreateInstance.restype = ctypes.HRESULT

shell32 = ctypes.WinDLL("shell32")
shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = (wintypes.LPCWSTR,)
shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.HRESULT


def _method(interface, index, *argtypes, restype=ctypes.HRESULT):
    """Method number `index` of a COM interface pointer's vtable."""
    vtable = ctypes.cast(interface, POINTER(POINTER(c_void_p))).contents
    prototype = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    function = prototype(vtable[index])
    return lambda *args: function(interface, *args)


def _query(interface, iid):
    result = c_void_p()
    _method(interface, 0, POINTER(GUID), POINTER(c_void_p))(byref(GUID.parse(iid)), byref(result))
    return result


def _release(interface):
    if interface:
        _method(interface, 2, restype=wintypes.ULONG)()


def _write_shortcut(path, target, app_id, icon_path):
    link = c_void_p()
    ole32.CoCreateInstance(
        byref(GUID.parse(CLSID_SHELL_LINK)), None, CLSCTX_INPROC_SERVER,
        byref(GUID.parse(IID_SHELL_LINK_W)), byref(link))
    store = persist = c_void_p()
    try:
        # IShellLinkW: SetDescription 7, SetWorkingDirectory 9, SetIconLocation 17, SetPath 20
        _method(link, 20, wintypes.LPCWSTR)(target)
        _method(link, 9, wintypes.LPCWSTR)(os.path.dirname(target))
        _method(link, 17, wintypes.LPCWSTR, ctypes.c_int)(icon_path, 0)
        _method(link, 7, wintypes.LPCWSTR)("TFR - Tools for Raz")

        # IPropertyStore: SetValue 6, Commit 7
        store = _query(link, IID_PROPERTY_STORE)
        key = PROPERTYKEY(GUID.parse(PKEY_APP_USER_MODEL_ID[0]), PKEY_APP_USER_MODEL_ID[1])
        text = ctypes.create_unicode_buffer(app_id)
        value = PROPVARIANT(vt=VT_LPWSTR, value=ctypes.cast(text, c_void_p))
        _method(store, 6, POINTER(PROPERTYKEY), POINTER(PROPVARIANT))(byref(key), byref(value))
        _method(store, 7)()

        # IPersistFile: Save 6
        persist = _query(link, IID_PERSIST_FILE)
        _method(persist, 6, wintypes.LPCWSTR, wintypes.BOOL)(path, True)
    finally:
        _release(persist)
        _release(store)
        _release(link)


# =========================
# Public
# =========================

def start_menu_folder():
    return os.path.join(os.environ["APPDATA"], r"Microsoft\Windows\Start Menu\Programs")


def create_shortcut(path, target, app_id, icon_path=None):
    """Write a .lnk at `path` that starts `target` and carries `app_id`.

    Runs COM in its own short-lived thread, so the caller's thread is untouched.
    """
    errors = []

    def work():
        try:
            ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
        except OSError as e:
            errors.append(e)
            return
        try:
            _write_shortcut(path, target, app_id, icon_path or target)
        except OSError as e:
            errors.append(e)
        finally:
            ole32.CoUninitialize()

    thread = threading.Thread(target=work, name="shortcut")
    thread.start()
    thread.join()
    if errors:
        raise errors[0]


def register(app_id, name, exe_path):
    """Use `app_id` for this process, with `name` and the .exe's icon in notifications.

    The Start menu shortcut `name`.lnk is (re)written each time, so it keeps
    pointing to the .exe that runs now. The ID is set only after the shortcut
    is written: without the shortcut, Windows would show the raw ID instead.
    Must run before any window is created.
    """
    shortcut = os.path.join(start_menu_folder(), f"{name}.lnk")
    create_shortcut(shortcut, exe_path, app_id)
    shell32.SetCurrentProcessExplicitAppUserModelID(app_id)
    return shortcut
