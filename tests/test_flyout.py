"""Windows desktop smoke tests. Uses in-memory settings and no tray actions."""

import copy
import dataclasses
import tkinter as tk
import unittest
from unittest.mock import patch

import TFR
import TFR as settings
import tray
import flyout


class FlyoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        flyout.enable_dpi_awareness()
        cls.root = tk.Tk()
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        self.app = TFR.TrayApp(copy.deepcopy(settings.DEFAULT_CONFIG))
        self.app.config["follow_system"] = False
        self.panel = flyout.Flyout(
            self.root, self.app._flyout_rows(), lambda: (42, 13.1, 31.1),
            self.app.get_setting, self.app.set_setting, lambda: None)
        self.addCleanup(self.panel.hide, False)

    def pump(self, ms):
        self.root.after(ms, self.root.quit)
        self.root.mainloop()

    @patch("shadow.animations_enabled", return_value=False)
    def test_layout(self, _):
        panel = self.panel
        place = panel._locate()
        for scale in (1, 1.75, 2.25):
            for color in ("black", "white"):
                self.app.config["panel_color"] = color
                panel._locate = lambda: dataclasses.replace(place, scale=scale)
                panel.show()
                self.assertTrue(panel.is_open)
                self.assertIsNone(panel._frame)
                x, y, w, h = panel._rect
                self.assertEqual(w, round(224 * scale))
                self.assertEqual(panel._shown_percent, 42)
                self.assertEqual(panel._theme.background, flyout.theme_for(color).background)
                panel._render("settings")
                panel._render("main")
                panel.hide()
                self.assertFalse(panel.is_open)
                self.assertIsNone(panel._timer)

    @patch("shadow.animations_enabled", return_value=False)
    def test_left_tray_click_with_mirrored_or_missing_rect(self, _):
        panel = self.panel
        for icon in ((1720, 1050), None, (203, 1050)):
            panel._locate = lambda: flyout._Place(
                flyout.ABE_BOTTOM, (0, 0, 1920, 1032), 1, icon)
            panel.toggle(point=(200, 1052))
            x, _, width, _ = panel._rect
            self.assertEqual(x + width // 2, 203 if icon == (203, 1050) else 200)
            panel.hide()

    @patch("flyout.user32.FindWindowExW", return_value=1)
    @patch("flyout.user32.GetWindowRect")
    def test_hidden_icon_uses_notification_corner(self, get_rect, _):
        panel = self.panel
        panel._place = flyout._Place(flyout.ABE_BOTTOM, (-1920, 0, 0, 1032), 1, None)
        panel._scale = 1
        for left, expected in ((-1920, -1908), (-320, -236)):
            def read_rect(hwnd, rect):
                rect._obj.left, rect._obj.right = left, left + 320
                return True
            get_rect.side_effect = read_rect
            self.assertEqual(panel._position(224, 180)[0], expected)

    @patch("flyout.user32.FindWindowExW", side_effect=[1, None])
    @patch("flyout.user32.GetWindowLongW", return_value=0x00400000)
    def test_rtl_without_notification_window(self, *_):
        self.assertTrue(flyout._tray_on_left((0, 0, 1920, 1032)))

    def test_auto_hidden_icon_and_negative_coordinates(self):
        panel = self.panel
        screen = (-2880, 0, 0, 1800)
        area = (-2880, 0, 0, 1692)
        icon = panel._icon_middle((-550, 1830, -514, 1866), flyout.ABE_BOTTOM, area, screen)
        panel._place = flyout._Place(flyout.ABE_BOTTOM, area, 2.25, icon)
        panel._scale = 2.25
        self.assertEqual(panel._position(504, 413), (-784, 1254))
        self.assertIsNone(panel._icon_middle((-550, 100, -514, 136),
                                             flyout.ABE_BOTTOM, area, screen))

    @patch("shadow.animations_enabled", return_value=True)
    def test_reverse_and_escape(self, _):
        panel = self.panel
        panel.show()
        self.pump(40)
        self.assertIsNotNone(panel._frame)
        panel.toggle()
        self.assertTrue(panel._closing)
        panel.toggle()
        self.pump(240)
        self.assertTrue(panel.is_open)
        self.assertIsNone(panel._frame)
        panel._set_hover(None)
        panel._canvas.event_generate("<Down>")
        self.assertEqual(panel._hovered, 0)
        panel._canvas.event_generate("<Escape>")
        self.pump(200)
        self.assertFalse(panel.is_open)
        self.assertIsNone(panel._shadow)

    @patch("shadow.animations_enabled", return_value=True)
    @patch("shadow.picture", return_value=None)
    def test_failed_capture(self, *_):
        self.panel.show()
        self.assertTrue(self.panel.is_open)
        self.assertIsNone(self.panel._frame)
        self.panel.hide()
        self.assertFalse(self.panel.is_open)

    @patch("shadow.animations_enabled", return_value=False)
    def test_focus_loss(self, _):
        self.panel.show()
        self.pump(75)
        other = tk.Toplevel(self.root)
        self.addCleanup(other.destroy)
        other.update_idletasks()
        other.focus_force()
        self.pump(180)
        self.assertFalse(self.panel.is_open)

    @patch("shadow.animations_enabled", return_value=False)
    def test_display_change(self, _):
        panel = self.panel
        panel.show()
        new_scale = 1.75 if panel._place.scale == 1.5 else 1.5
        panel._locate = lambda: dataclasses.replace(panel._place, scale=new_scale)
        panel.environment_changed()
        self.pump(1150)
        self.assertFalse(panel.is_open)

    @patch("shadow.animations_enabled", return_value=False)
    def test_dropdown_and_escape(self, _):
        panel = self.panel
        panel.show("settings")
        panel._targets[-1].click()
        self.pump(100)
        self.assertIsNotNone(panel._dropdown)
        panel._dropdown.canvas.event_generate("<Down>")
        panel._dropdown.canvas.event_generate("<Escape>")
        self.pump(100)
        self.assertIsNone(panel._dropdown)
        self.assertTrue(panel.is_open)

    def test_tray_sizes(self):
        for size in (16, 28, 36):
            for percent in (0, 9, 42, 99, 100):
                for color in (TFR.BLACK, TFR.WHITE):
                    image = tray.create_icon(percent, color, size)
                    self.assertEqual(image.size, (size, size))
                    self.assertTrue(image.getbbox())
