"""Windows regression tests using temporary settings and simulated system events."""

import copy
import json
import os
import tempfile
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import bluetooth as bt
import display_scale
import TFR as settings
import TFR
import tray
import wmc as memory_cleaner


class ConfigTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.json"

    def test_legacy_and_partial_settings(self):
        self.path.write_text(json.dumps({
            "display_id": 4, "features": {"glidex": False, "utorrent": "yes"},
            "future": {"key": 7}, "refresh_interval_seconds": True,
            "bluetooth_idle_timeout": 45, "display_scales": [175, 999],
        }), encoding="utf-8-sig")
        with self.assertLogs("TFR", "WARNING"):
            config = settings.load_config(self.path)
        self.assertNotIn("display_id", config)
        self.assertFalse(config["features"]["glidex"])
        self.assertFalse(config["features"]["utorrent"])
        self.assertEqual(config["refresh_interval_seconds"], 0.5)
        self.assertEqual(config["display_scales"], [175, 225])
        self.assertEqual(config["bluetooth_idle_timeout"], 30)
        self.assertTrue(settings.save_config(config, self.path))
        self.assertEqual(settings.load_config(self.path)["future"], {"key": 7})

    def test_recover_corruption(self):
        config = settings.load_config(self.path)
        config["included"] = ["display_scale", "optimize_memory", "rotate_pdf", "glidex"]
        config["bluetooth_auto_off"] = False
        settings.save_config(config, self.path)
        settings.save_config(dict(config, panel_color="white"), self.path)
        for invalid in (b'{', b'[]', b'\xff'):
            self.path.write_bytes(invalid)
            with self.assertLogs("TFR", "WARNING"):
                self.assertEqual(settings.load_config(self.path), config)
            self.assertEqual(self.path.read_bytes(), invalid)
        self.path.unlink()
        with self.assertLogs("TFR", "WARNING"):
            self.assertEqual(settings.load_config(self.path), config)

    def test_interrupted_write(self):
        config = settings.load_config(self.path)
        previous = self.path.read_bytes()
        replace = os.replace

        def fail_primary(temp, target):
            if target == self.path:
                raise PermissionError("file locked")
            replace(temp, target)

        with patch("TFR.os.replace", fail_primary), self.assertLogs("TFR", "ERROR"):
            self.assertFalse(settings.save_config(dict(config, follow_system=False), self.path))
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertFalse(list(self.path.parent.glob("*.tmp")))


class BluetoothTests(unittest.TestCase):
    def setUp(self):
        self.root = Mock()
        self.jobs = {}
        self.root.after.side_effect = self.schedule
        self.root.after_cancel.side_effect = self.jobs.pop
        self.service = bt.AutoOff(self.root, lambda callback: callback())
        self.service._rt = Mock()
        self.service.timeout_minutes = 20
        self.session = self.service._session = bt._Session()
        self.addCleanup(self.service.close)

    def schedule(self, delay, callback):
        self.jobs[callback] = delay
        return callback

    def test_partial_subscription(self):
        watcher = self.service._rt.DeviceInformation.create_watcher.return_value
        watcher.add_removed.side_effect = OSError("unavailable")
        watcher.remove_added.side_effect = OSError("device gone")
        with self.assertLogs("TFR", "WARNING"):
            self.service._start_watcher(self.session)
        watcher.remove_added.assert_called_once()
        watcher.remove_updated.assert_called_once()
        self.assertIsNone(self.session.watcher)
        self.assertTrue(self.session.watcher_failed)
        self.assertEqual(list(self.jobs.values()), [5000])

    def test_stale_callback(self):
        queued = []
        self.service.call_in_ui = queued.append
        self.service._start_watcher(self.session)
        tokens = self.session.watcher_tokens
        self.service._devices_listed(self.session, tokens, None, None)
        self.service._start_watcher(self.session)
        queued.pop()()
        self.assertFalse(self.session.devices_known)
        self.assertFalse(self.jobs)

    @patch("bluetooth._PowerNotification")
    def test_initialization_failure_is_bounded(self, power):
        self.service.close()
        api = self.service._rt.Radio.get_radios_async
        api.side_effect = OSError("radio unavailable")
        with self.assertLogs("TFR", "ERROR"):
            self.service.configure(True, 20)
            for delay in (5000, 30000):
                self.service._recover(self.service._session)
                self.assertEqual(list(self.jobs.values()), [delay])
                callback, _ = self.jobs.popitem()
                callback()
        self.assertFalse(self.jobs)
        self.assertEqual(api.call_count, 3)
        self.service.close()
        self.service.close()
        power.assert_called_once()
        power.return_value.close.assert_called_once()

    @patch("bluetooth._PowerNotification")
    def test_repeated_sleep_wake(self, power):
        self.service.close()
        self.service.configure(True, 20)
        for _ in range(50):
            session = self.service._session
            session.devices_known = session.radio_on = True
            self.service._evaluate()
            self.assertEqual(len(self.jobs), 1)
            self.service._on_sleep(session)
            self.service._evaluate()
            self.assertFalse(self.jobs)
            self.service._on_wake(session)
            self.service._post(session, self.fail, "late callback")
            self.assertEqual(len(self.service._session.pending), 1)
        self.service.close()
        power.assert_called_once()
        power.return_value.close.assert_called_once()
        self.assertFalse(self.jobs)

    def test_connection_cancels_shutdown(self):
        self.session.devices_known = self.session.radio_on = True
        self.service._evaluate()
        stale = self.service._countdown
        self.service._on_device(self.session, "device", None)
        self.assertFalse(self.jobs)
        self.service._on_countdown_end(stale)
        self.service._rt.DeviceInformation.find_all_async.assert_not_called()
        self.service._on_device(self.session, "device", False)
        self.assertEqual(len(self.jobs), 1)
        self.service._on_device(self.session, "device", True)
        self.assertFalse(self.jobs)

    def test_synchronous_winrt_failure(self):
        self.session.devices_known = self.session.radio_on = True
        self.service._evaluate()
        callback, _ = self.jobs.popitem()
        self.service._rt.DeviceInformation.find_all_async.side_effect = OSError("offline")
        with self.assertLogs("TFR", "WARNING"):
            callback()
        self.assertEqual(list(self.jobs.values()), [1200000])
        self.service._rt.Radio.request_access_async.assert_not_called()


class FakePowerNotification:
    """Like Windows: callbacks come on other threads, and close() waits for
    the ones still running (here for a limited time, to fail instead of hang)."""

    created = []

    def __init__(self, on_sleep, on_wake):
        self.on_sleep, self.on_wake = on_sleep, on_wake
        self.running = []
        self.closed = self.stuck = False
        self.created.append(self)

    def fire(self, callback):
        thread = threading.Thread(target=callback, daemon=True)
        self.running.append(thread)
        thread.start()

    def close(self):
        self.closed = True
        for thread in self.running:
            thread.join(timeout=1)
            self.stuck = self.stuck or thread.is_alive()


class PowerDeadlockTests(unittest.TestCase):
    """Windows' unregister call waits for running callbacks, so a callback must
    never wait for the tkinter thread. This froze TFR 1.7.0 after a wake."""

    def setUp(self):
        FakePowerNotification.created = []
        patcher = patch("bluetooth._PowerNotification", FakePowerNotification)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.root = tk.Tk()
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        # From another thread, after() waits until the tkinter thread is free
        self.service = bt.AutoOff(self.root, lambda func: self.root.after(0, func))
        self.service._rt = Mock()
        self.errors = []
        self.root.report_callback_exception = lambda *error: self.errors.append(error)

    def run_ui(self, action):
        self.root.after(0, action)
        self.root.after(1500, self.root.quit)
        self.root.mainloop()
        self.assertFalse(self.errors)
        self.assertFalse([power for power in FakePowerNotification.created if power.stuck])

    def test_event_during_wake(self):
        handled = []
        on_sleep, on_wake = self.service._on_sleep, self.service._on_wake

        def slow_wake(session):
            handled.append("wake")
            if len(handled) == 1:   # Windows reports more while this wake is handled
                power = FakePowerNotification.created[-1]
                power.fire(power.on_sleep)
                time.sleep(0.1)
                power.fire(power.on_wake)
                time.sleep(0.1)
            on_wake(session)

        def sleep(session):
            handled.append("sleep")
            on_sleep(session)

        self.service._on_wake, self.service._on_sleep = slow_wake, sleep

        def start():
            self.service.configure(True, 20)
            power = FakePowerNotification.created[0]
            power.fire(power.on_wake)

        self.run_ui(start)
        self.assertEqual(handled, ["wake", "sleep", "wake"])
        self.assertFalse(self.service._session.asleep)
        self.assertEqual(len(FakePowerNotification.created), 1)
        self.service.close()
        self.assertTrue(FakePowerNotification.created[0].closed)

    def test_event_while_turning_off(self):
        def start():
            self.service.configure(True, 20)
            power = FakePowerNotification.created[0]
            power.fire(power.on_wake)
            time.sleep(0.1)
            self.service.configure(False, 20)

        self.run_ui(start)
        self.assertTrue(FakePowerNotification.created[0].closed)
        self.assertIsNone(self.service._session)


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.app = TFR.TrayApp(copy.deepcopy(settings.DEFAULT_CONFIG))

    def test_visibility_is_shared(self):
        rows = self.app._flyout_rows()
        self.assertEqual([row.key for row in rows], list(settings.FEATURES))
        menu = self.app._build_menu()
        self.assertEqual([item.text for item in menu.items if item.visible],
                         ["Toggle Display Scale", "Optimize Memory", "Open WMC", "Rotate PDF", "Open GlideX", "Exit"])
        self.app.config["features"]["optimize_memory"] = False
        self.assertFalse(any(item.visible and item.text == "Open WMC" for item in menu.items))

    def test_worker_reservation(self):
        lock = threading.Lock()
        with patch("TFR.threading.Thread") as thread:
            self.app._start_action("test", lock, Mock())
            self.app._start_action("test", lock, Mock())
            thread.assert_called_once()
            thread.call_args.kwargs["target"]()
        self.assertFalse(lock.locked())

    def test_ignore_late_ui_work(self):
        self.app._ui_running = True
        self.app.root = Mock()
        work = Mock()
        self.app.call_in_ui(work)
        callback = self.app.root.after.call_args.args[1]
        self.app._stop.set()
        callback()
        work.assert_not_called()

    def test_session_notifications(self):
        receiver = Mock(_paused=False, _hwnd=42, _interval=500)
        receiver._resume.side_effect = lambda: tray.TrayIcon._resume(receiver)
        with patch("tray.user32.KillTimer", return_value=1) as kill, \
                patch("tray.user32.SetTimer", return_value=1) as start:
            for event in (2, 4, 7):
                tray.TrayIcon._session_changed(receiver, event, 0)
            tray.TrayIcon._on_timer(receiver, 1, 0)
            receiver._sample.assert_not_called()
            for event in (1, 3, 8):
                tray.TrayIcon._session_changed(receiver, event, 0)
            tray.TrayIcon._on_timer(receiver, 1, 0)
            receiver._sample.assert_called_once_with(1, 0)
            kill.assert_called_once_with(42, 1)
            start.assert_called_once_with(42, 1, 500, None)
        self.assertEqual(receiver.app.dismiss_panel.call_count, 3)
        self.assertEqual(receiver.refresh.call_count, 3)

    def test_explorer_recovery_is_bounded(self):
        receiver = Mock(visible=True, next_style_check=float("inf"), shown=(42, tray.WHITE, 36))
        receiver.app.tray_icon_rect.return_value = None
        receiver._restore_attempts = 3
        with patch("tray.read_ram_percent", return_value=42), self.assertLogs("TFR", "WARNING"):
            for _ in range(100):
                tray.TrayIcon._sample(receiver, 1, 0)
        self.assertEqual(receiver._show.call_count, 3)
        self.assertEqual(receiver.app.tray_icon_rect.call_count, 3)

    @patch("display_scale.displays", return_value=[SimpleNamespace(path="new", name="Main")])
    def test_missing_monitor(self, _):
        with patch("display_scale.set_scale") as apply:
            self.assertIsNone(display_scale.current_percent("old"))
            with self.assertRaises(display_scale.DisplayScaleError):
                display_scale.toggle("old", [175, 225])
            apply.assert_not_called()

    @patch("wmc.os.path.exists", return_value=False)
    def test_missing_cleaner(self, _):
        with self.assertRaises(memory_cleaner.WmcError):
            memory_cleaner.optimize("missing.exe")
