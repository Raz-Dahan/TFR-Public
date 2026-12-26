"""Public setup and migration tests. Never write to the real Startup folder."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import TFR
import app_identity
import installer
import wizard


class PublicTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        startup = self.base / "Startup"
        startup.mkdir()
        paths = patch.multiple(
            installer, STARTUP_DIR=startup, STARTUP_LINK=startup / "TFR.lnk",
            LEGACY_EXE=startup / "TFR.exe",
            INSTALLED_EXE=self.base / "Programs" / "TFR" / "TFR.exe")
        paths.start()
        self.addCleanup(paths.stop)
        self.source = self.base / "Wizard.exe"
        self.source.write_bytes(b"test build")

    def test_upgrade_and_uninstall(self):
        installer.LEGACY_EXE.write_bytes(b"old")
        self.assertEqual(installer.existing_install(), installer.LEGACY_EXE)
        installer.install_exe(self.source)
        self.assertEqual(installer.INSTALLED_EXE.read_bytes(), self.source.read_bytes())
        self.assertTrue(installer.LEGACY_EXE.exists())
        installer.configure_startup(True, app_identity.APP_ID)
        self.assertFalse(installer.LEGACY_EXE.exists())
        self.assertTrue(installer.STARTUP_LINK.is_file())
        self.assertEqual(installer.existing_install(), installer.INSTALLED_EXE)
        installer.remove_installed_exe()
        self.assertFalse(installer.STARTUP_LINK.exists())
        self.assertIsNone(installer.existing_install())

    def test_manual_start(self):
        installer.install_exe(self.source)
        installer.configure_startup(False, app_identity.APP_ID)
        self.assertFalse(list(installer.STARTUP_DIR.iterdir()))
        with patch.object(installer, "is_frozen", return_value=True):
            with patch("sys.executable", str(installer.INSTALLED_EXE)):
                self.assertEqual(TFR.start_mode([]), "run")
                self.assertEqual(TFR.start_mode(["--setup"]), "setup")
            with patch("sys.executable", str(self.source)):
                self.assertEqual(TFR.start_mode([]), "setup")

    def test_wizard_sign_in_choice(self):
        setup = wizard.Wizard("setup", TFR.DEFAULT_CONFIG, False, None, self.base, "1.7.0")
        with patch.object(installer, "is_frozen", return_value=True), \
                patch("wizard.tk.Tk.mainloop"), patch("bluetooth.check_radio"), \
                patch("display_scale.displays", return_value=[]), \
                patch.object(installer, "find_utorrent", return_value=None), \
                patch.object(installer, "find_wmc", return_value=None):
            try:
                setup.run()
                self.assertFalse(setup.start_with_windows)
                setup._show("ready")
                setup._hits[0].click()
                self.assertTrue(setup.start_with_windows)
                setup.installed_version = "1.5.1"
                setup._show("update")
                setup._hits[0].click()
                self.assertFalse(setup.start_with_windows)
            finally:
                if setup.root:
                    setup.root.destroy()

    @patch("app_identity.create_shortcut", side_effect=PermissionError("blocked"))
    def test_blocked_shortcut(self, create):
        installer.install_exe(self.source)
        setup = wizard.Wizard("setup", TFR.DEFAULT_CONFIG, False, None, self.base, "1")
        setup.start_with_windows = True
        with self.assertLogs("TFR", "ERROR"):
            setup._apply_startup()
        create.assert_called_once_with(str(installer.STARTUP_LINK),
                                       str(installer.INSTALLED_EXE), app_identity.APP_ID)
        self.assertTrue(setup.startup_warning)
        self.assertTrue(installer.INSTALLED_EXE.is_file())

    def test_excluded_features_stay_off(self):
        path = self.base / "config.json"
        path.write_text(json.dumps({"included": ["text_color"],
                                    "features": {"text_color": True, "glidex": True},
                                    "bluetooth_auto_off": True}))
        config = TFR.load_config(path)
        self.assertFalse(config["bluetooth_auto_off"])
        self.assertEqual([k for k, v in config["features"].items() if v], ["text_color"])
