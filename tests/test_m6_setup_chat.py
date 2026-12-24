"""First-run chat guide: MAA reuse rules, the parallel prepare step, and the login step."""

from pathlib import Path
import tempfile
import threading
import types
import unittest
from unittest import mock

from tests import windows_stand_ins  # noqa: F401
import game_update
import maa_update
import run_daily
import setup_tools


class MaaVersionTests(unittest.TestCase):
    def test_version_usable(self):
        self.assertTrue(maa_update.version_usable("v5.0.0"))
        self.assertTrue(maa_update.version_usable("v5.12.3"))
        self.assertFalse(maa_update.version_usable("v4.28.8"))
        self.assertFalse(maa_update.version_usable(None))
        self.assertFalse(maa_update.version_usable("nightly"))


class EnsureMaaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.player = Path(self.tmp.name) / "MAA"
        self.managed = Path(self.tmp.name) / "state" / "components" / "MAA"
        self.reports = []
        patches = [
            mock.patch.object(setup_tools, "MANAGED_MAA", self.managed),
            mock.patch.object(setup_tools, "download_maa", return_value={"maa_dir": str(self.managed)}),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def report(self, state, note):
        self.reports.append((state, note))

    def test_usable_player_copy_is_reused(self):
        with mock.patch.object(setup_tools, "find_installations", return_value={"maa": self.player}), \
                mock.patch.object(setup_tools, "installed_maa_version", return_value="v5.20.0"):
            result = setup_tools.ensure_maa(report=self.report)
        self.assertEqual(result, {"maa_dir": str(self.player), "source": "existing", "version": "v5.20.0"})
        setup_tools.download_maa.assert_not_called()
        self.assertEqual(self.reports[-1][0], "ok")

    def test_old_player_copy_gets_a_separate_managed_copy(self):
        with mock.patch.object(setup_tools, "find_installations", return_value={"maa": self.player}), \
                mock.patch.object(setup_tools, "installed_maa_version", return_value="v4.28.0"):
            result = setup_tools.ensure_maa(report=self.report)
        setup_tools.download_maa.assert_called_once_with(self.managed, reuse_existing=True)
        self.assertEqual(result["maa_dir"], str(self.managed))
        self.assertEqual(result["source"], "managed")
        self.assertEqual(result["old_dir"], str(self.player))
        self.assertIn("版本太旧", self.reports[0][1])
        self.assertIn("没动", self.reports[-1][1])

    def test_unreadable_version_is_treated_as_too_old(self):
        with mock.patch.object(setup_tools, "find_installations", return_value={"maa": self.player}), \
                mock.patch.object(setup_tools, "installed_maa_version", return_value=None):
            result = setup_tools.ensure_maa()
        self.assertEqual(result["source"], "managed")

    def test_managed_copy_is_used_without_a_version_check(self):
        self.managed.mkdir(parents=True)
        with mock.patch.object(setup_tools, "find_installations", return_value={"maa": self.managed}), \
                mock.patch.object(setup_tools, "installed_maa_version") as version:
            result = setup_tools.ensure_maa()
        version.assert_not_called()
        self.assertEqual(result["source"], "managed")

    def test_missing_maa_is_downloaded(self):
        with mock.patch.object(setup_tools, "find_installations", return_value={}):
            result = setup_tools.ensure_maa(report=self.report)
        self.assertEqual(result["source"], "managed")
        self.assertEqual(self.reports[0], ("busy", "没找到，正在下载"))


class PrepareTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.lock = threading.Lock()

        def row(name, state, note, pct=None, stream=None):
            with self.lock:
                self.rows.append((name, state, note))

        patch = mock.patch.object(setup_tools, "emit_setup_row", side_effect=row)
        patch.start()
        self.addCleanup(patch.stop)

    def states(self, name):
        return [(state, note) for row, state, note in self.rows if row == name]

    def test_existing_mumu_waits_for_the_player_to_pick_an_instance(self):
        instances = [{"index": 0, "name": "MuMu 12", "running": False, "has_arknights": None},
                     {"index": 1, "name": "小号", "running": True, "has_arknights": True}]
        with mock.patch.object(setup_tools, "ensure_maa", return_value={"maa_dir": "D:/MAA", "source": "existing"}), \
                mock.patch.object(setup_tools, "find_installations", return_value={"mumu": Path("C:/MuMu")}), \
                mock.patch.object(setup_tools, "list_instances", return_value=instances), \
                mock.patch.object(setup_tools, "download_latest_apk") as apk, \
                mock.patch.object(setup_tools, "download_mumu") as mumu:
            result = setup_tools.prepare()
        apk.assert_not_called()
        mumu.assert_not_called()
        self.assertEqual(result["instances"], instances)
        self.assertFalse(result["mumu_installed"])
        self.assertEqual(result["apk"], "")
        self.assertEqual(self.states("game")[-1], ("wait", "等你选好用哪个模拟器"))
        self.assertEqual(self.states("mumu")[-1][0], "ok")

    def test_fresh_pc_downloads_the_game_while_mumu_installs(self):
        apk_started = threading.Event()
        order = []

        def download_apk(folder):
            order.append("apk")
            apk_started.set()
            return Path(folder) / "arknights-latest.apk"

        def wait_mumu():
            # The game download must not wait for the MuMu installation to finish.
            self.assertTrue(apk_started.wait(5))
            order.append("mumu installed")
            return {"mumu_dir": "C:/MuMu", "instances": [{"index": 0, "name": "MuMu 12", "running": False, "has_arknights": False}]}

        with mock.patch.object(setup_tools, "ensure_maa", return_value={"maa_dir": "M", "source": "managed"}), \
                mock.patch.object(setup_tools, "find_installations", return_value={}), \
                mock.patch.object(setup_tools, "download_mumu", side_effect=lambda: order.append("installer") or {"installer": "x.exe"}), \
                mock.patch.object(setup_tools, "start_installer") as start, \
                mock.patch.object(setup_tools, "wait_mumu", side_effect=wait_mumu), \
                mock.patch.object(setup_tools, "download_latest_apk", side_effect=download_apk):
            result = setup_tools.prepare()
        start.assert_called_once_with("x.exe")
        self.assertEqual(order[0], "installer")
        self.assertEqual(order[-1], "mumu installed")
        self.assertTrue(result["mumu_installed"])
        self.assertTrue(result["apk"].endswith("arknights-latest.apk"))
        self.assertIn(("user", "安装包已下载，请在弹出的窗口里完成安装"), self.states("mumu"))
        self.assertEqual(self.states("game")[-1], ("wait", "安装包已下载，等 MuMu 装好"))

    def test_failures_are_reported_per_row_and_together(self):
        with mock.patch.object(setup_tools, "ensure_maa", side_effect=OSError("国内镜像和 GitHub 都没连上")), \
                mock.patch.object(setup_tools, "find_installations", return_value={}), \
                mock.patch.object(setup_tools, "download_mumu", side_effect=OSError("网络不通")), \
                mock.patch.object(setup_tools, "download_latest_apk") as apk:
            with self.assertRaises(RuntimeError) as raised:
                setup_tools.prepare()
        apk.assert_not_called()
        self.assertIn("MAA：", str(raised.exception))
        self.assertIn("MuMu：", str(raised.exception))
        self.assertEqual(self.states("maa")[-1][0], "fail")
        self.assertEqual(self.states("mumu")[-1][0], "fail")
        self.assertEqual(self.states("game")[-1], ("wait", "等待中"))


class GameApkTests(unittest.TestCase):
    def test_predownloaded_apk_is_installed_without_downloading_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            apk = Path(tmp) / "arknights-latest.apk"
            apk.write_bytes(b"PK\x03\x04")
            versions = iter([None, "2.6.1"])
            with mock.patch.object(game_update, "installed_version", side_effect=lambda *a: next(versions)), \
                    mock.patch.object(game_update, "latest_version", return_value=("2.6.1", "res")), \
                    mock.patch.object(game_update, "download_apk") as download, \
                    mock.patch.object(game_update, "adb_command", return_value="Success") as adb, \
                    mock.patch.object(game_update, "heartbeat"):
                result = game_update.ensure_game("adb", "127.0.0.1:16384", apk=apk)
        download.assert_not_called()
        self.assertIn(str(apk), adb.call_args.args)
        self.assertEqual(result["action"], "installed")


class SetupLoginTests(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.events = []
        settings = types.SimpleNamespace(instance="1", mumu_dir=Path("C:/MuMu"), maa_dir="M")
        patches = [
            mock.patch.object(run_daily, "load_config", return_value=settings),
            mock.patch.object(run_daily, "start_emulator", return_value=("adb", "127.0.0.1:16416")),
            mock.patch.object(run_daily, "mumu_command"),
            mock.patch.object(run_daily, "bring_game_to_front"),
            mock.patch.object(run_daily, "startup_only", return_value=True),
            mock.patch.object(run_daily.time, "sleep"),
            mock.patch.object(run_daily, "emit_setup_row", side_effect=lambda r, s, n, **k: self.rows.append((r, s, n))),
            mock.patch.object(run_daily, "emit_event", side_effect=self.events.append),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_remembered_account_needs_no_player_login(self):
        with mock.patch.object(run_daily, "needs_official_login", return_value=False), \
                mock.patch.object(run_daily, "probe_home", side_effect=[False, True, True]):
            result = run_daily.setup_login(startup_every=0)
        self.assertEqual(result, {"remembered": True})
        self.assertNotIn(("login", "user", "请在模拟器窗口里登录账号"), self.rows)
        self.assertEqual(self.rows[-1], ("login", "ok", "已进入游戏首页"))
        self.assertEqual(self.events[-1], {"event": "setup_login", "phase": "home", "remembered": True})

    def test_login_screen_asks_the_player_then_clears_popups(self):
        with mock.patch.object(run_daily, "needs_official_login", side_effect=[True, True, False, False, False]), \
                mock.patch.object(run_daily, "probe_home", side_effect=[False, True, True]):
            result = run_daily.setup_login()
        self.assertEqual(result, {"remembered": False})
        self.assertIn(("login", "user", "请在模拟器窗口里登录账号"), self.rows)
        self.assertIn(("login", "busy", "已登录，正在关掉公告和签到…"), self.rows)
        self.assertEqual(self.events[0], {"event": "setup_login", "phase": "login"})
        run_daily.startup_only.assert_called()

    def test_cancel_stops_waiting(self):
        with tempfile.TemporaryDirectory() as tmp:
            probe = Path(tmp) / "probe.sig"
            probe.write_text("cancel", encoding="utf-8")
            with mock.patch.object(run_daily, "needs_official_login", return_value=True):
                with self.assertRaises(run_daily.LoginRequired):
                    run_daily.setup_login(probe)


if __name__ == "__main__":
    unittest.main()
