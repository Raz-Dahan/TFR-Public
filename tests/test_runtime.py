"""Windows-only runtime parity and resource lifetime checks."""

import ctypes
import io
import unittest
from unittest.mock import Mock, patch

import psutil

import shadow
import tray


class RuntimeTests(unittest.TestCase):
    def test_percent_rounding(self):
        # GlobalMemoryStatusEx.dwMemoryLoad alone does not preserve rounding.
        for used in range(10001):
            expected = round(round(used / 10000 * 100, 1))
            self.assertEqual(tray._percent(10000, 10000 - used), expected)

    def test_live_memory(self):
        self.assertEqual(ctypes.sizeof(tray._MemoryStatus), 64)
        total, available = tray._physical_memory()
        self.assertEqual(total, psutil.virtual_memory().total)
        self.assertTrue(0 < available <= total)

    @patch("tray._memory_status", return_value=False)
    def test_memory_fallback(self, _):
        with patch("psutil.virtual_memory", return_value=Mock(total=8 << 30, available=3 << 30)):
            self.assertEqual(tray.read_memory(), (62, 5.0, 8.0))
            self.assertEqual(tray.read_ram_percent(), 62)

    def test_default_action_preserves_menu(self):
        icon = Mock(_paused=False)
        tray.TrayIcon.__call__(icon)
        icon.menu.assert_called_once_with(icon)
        icon.update_menu.assert_not_called()

    def test_resume_retry_on_interaction(self):
        icon = Mock(_paused=True, _hwnd=123, _interval=500)
        icon._resume.side_effect = lambda: tray.TrayIcon._resume(icon)
        with patch("tray.user32.SetTimer", side_effect=[0, 1]):
            with self.assertLogs("TFR", "ERROR"):
                tray.TrayIcon._session_changed(icon, 8, 0)
            self.assertTrue(icon._paused)
            tray.TrayIcon.__call__(icon)
            self.assertFalse(icon._paused)
            icon.refresh.assert_called_once()

    def test_windows_icon_pixels(self):
        # Compare native DrawIconEx output with the Phase 2 PNG path.
        user = ctypes.WinDLL("user32")
        user.DestroyIcon.argtypes = (ctypes.c_void_p,)
        user.DrawIconEx.argtypes = (
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint)

        def render(handle, surface, size):
            self.assertTrue(handle)
            try:
                surface.write(bytes((60, 60, 60, 255)) * (size * size))
                self.assertTrue(user.DrawIconEx(surface.dc, 0, 0, handle, size, size, 0, None, 3))
                return surface.read()
            finally:
                self.assertTrue(user.DestroyIcon(handle))

        for size in (16, 28, 36):
            surface = shadow._Bitmap(size, size)
            try:
                for color in (tray.WHITE, tray.BLACK):
                    for value in range(101):
                        image = tray.create_icon(value, color, size)
                        stream = io.BytesIO()
                        image.save(stream, "PNG")
                        png = stream.getvalue()
                        old = tray.user32.CreateIconFromResourceEx(
                            png, len(png), True, 0x00030000, size, size, 0)
                        expected = render(old, surface, size)
                        self.assertEqual(render(tray.icon_handle(image), surface, size), expected,
                                         (size, color, value))
            finally:
                surface.close()
