import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from tests import windows_stand_ins  # noqa: F401
import setup_tools

ROOT = Path(__file__).resolve().parent.parent


class EmulatorPickerMetadataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "state"
        self.mumu = Path(self.tmp.name) / "mumu"
        self.mumu.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_list_instances_reports_running_and_arknights_status(self):
        # Instance 0: running + has Arknights
        # Instance 1: running + no Arknights
        # Instance 2: stopped + has prior run history -> has_arknights True
        # Instance 3: stopped + no prior history -> has_arknights None
        (self.state / "runs" / "mumu-2" / "2026-06-01").mkdir(parents=True)

        info_payload = json.dumps({
            "0": {"index": 0, "name": "方舟大号", "is_process_started": True, "is_android_started": True},
            "1": {"index": 1, "name": "其他游戏", "is_process_started": True, "is_android_started": True},
            "2": {"index": 2, "name": "方舟小号", "is_process_started": False, "is_android_started": False},
            "3": {"index": 3, "name": "新模拟器", "is_process_started": False, "is_android_started": False},
        })

        def fake_run(cmd, **_kwargs):
            if "info" in cmd and "all" in cmd:
                return subprocess.CompletedProcess(cmd, 0, stdout=info_payload, stderr="")
            if "app" in cmd and "0" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0,
                    stdout=json.dumps({"0": {"package_name": "com.hypergryph.arknights", "version": "2.4.01"}}),
                    stderr="",
                )
            if "app" in cmd and "1" in cmd:
                return subprocess.CompletedProcess(
                    cmd, 0,
                    stdout=json.dumps({"1": {"errcode": -1, "errmsg": "not installed"}}),
                    stderr="",
                )
            raise AssertionError(f"Unexpected command: {cmd}")

        with mock.patch.object(setup_tools, "STATE_DIR", self.state), \
             mock.patch.object(setup_tools.subprocess, "run", side_effect=fake_run):
            result = setup_tools.list_instances(self.mumu)

        self.assertEqual(len(result), 4)
        self.assertEqual(result[0], {"index": 0, "name": "方舟大号", "running": True, "has_arknights": True})
        self.assertEqual(result[1], {"index": 1, "name": "其他游戏", "running": True, "has_arknights": False})
        self.assertEqual(result[2], {"index": 2, "name": "方舟小号", "running": False, "has_arknights": True})
        self.assertEqual(result[3], {"index": 3, "name": "新模拟器", "running": False, "has_arknights": None})


class InstallerAndBrandingTests(unittest.TestCase):
    def test_installer_preserves_upgrade_identifiers_and_restores_desktop_shortcut(self):
        iss = (ROOT / "windows" / "installer.iss").read_text(encoding="utf-8")
        self.assertIn('#define DisplayName "MAD方舟日常托管"', iss)
        self.assertIn('AppUserModelID: "MaaAutomatesDailies.Launcher"', iss)
        self.assertIn('Subkey: "Software\\Classes\\maaautomatesdailies"', iss)
        self.assertIn('Subkey: "Software\\Classes\\maaautomatesdailies-login"', iss)
        self.assertIn('[InstallDelete]', iss)
        self.assertIn('{userprograms}\\{#Product}.lnk', iss)
        self.assertIn('{userdesktop}\\{#DisplayName}', iss)
        # Every install puts a missing desktop shortcut back; no one-time flag.
        self.assertNotIn('ShouldCreateDesktopShortcut', iss)
        self.assertNotIn('DesktopShortcutOffered', iss)

    def test_notify_daily_accepts_resolution_stage(self):
        ps1 = (ROOT / "notify-daily.ps1").read_text(encoding="utf-8")
        self.assertIn("'Resolution'", ps1)


if __name__ == "__main__":
    unittest.main()
