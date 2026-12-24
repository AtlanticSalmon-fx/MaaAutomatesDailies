"""One-off runs, retries and damaged state files must not disturb the daily routine."""

from datetime import datetime
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import windows_stand_ins  # noqa: F401
from daily_notifications import DailyAttempt
import diagnostics
from maa_config import CST, Settings
import run_daily
import run_history


GAME = {"action": "current", "resource_version": "v1"}


class RunRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.day = run_daily.game_day()
        self.folder = self.root / "runs/mumu-0" / self.day
        self.modules = []
        self.progress = {"completed": ["StartUp"], "queue_complete": True}
        logs = logging.FileHandler(self._log(), encoding="utf-8")
        logs.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        run_daily.LOG.addHandler(logs)
        level = run_daily.LOG.level
        run_daily.LOG.setLevel(logging.INFO)
        self.addCleanup(run_daily.LOG.setLevel, level)
        self.addCleanup(logs.close)
        self.addCleanup(run_daily.LOG.removeHandler, logs)
        for name, value in (("STATE", self.root), ("run_module", self.fake_module), ("ensure_idle", lambda: None),
                            ("start_emulator", lambda *_a, **_k: ("adb", "127.0.0.1:16384")),
                            ("ensure_game", lambda *_a, **_k: dict(GAME)), ("open_game", lambda *_a: None),
                            ("verify_resources", lambda *_a: "v1"), ("core_version", lambda _d: "v6"),
                            ("shutdown_emulator", lambda _s: "closed"),
                            ("configure_logging", lambda _d: None)):
            patcher = patch.object(run_daily, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _log(self):
        path = self.root / "logs" / (self.day + ".log")
        path.parent.mkdir(parents=True)
        return path

    def fake_module(self, script, args, attempt=None, *, note=None):
        self.modules.append(script)
        if script == "maa_run.py" and "--check" not in args:
            run_daily.LOG.info("START Fight")
            identity = ["127.0.0.1:16384", "Official",
                        run_daily.daily_digest(attempt.settings, attempt.day)]
            args[args.index("--checkpoint") + 1].write_text(
                json.dumps({"identity": identity, **self.progress}), encoding="utf-8")

    def attempt(self, **settings):
        return DailyAttempt(self.day, settings=Settings(self.root, self.root, "0", **settings))

    def main(self, *argv):
        with patch("sys.argv", ["run_daily.py", *argv]), \
                patch.object(run_daily, "load_config", return_value=self.attempt().settings):
            return run_daily.main()

    def today(self):
        return run_history.launcher_status(self.root, "0", datetime.now(CST), sched={}, running=False)

    def test_successful_one_off_or_check_does_not_mark_the_day_as_failed(self):
        for argv in (["--award"], ["--fight", "1-7"], ["--check"]):
            with self.subTest(argv=argv):
                self.assertEqual(self.main(*argv), 0)
                status = self.today()
                self.assertEqual(status["days"][-1]["status"], "empty")
                self.assertFalse(status["needs_attention"])

    def test_fight_that_could_not_be_entered_is_not_reported_as_done(self):
        self.progress = {"completed": ["StartUp"], "skipped": {"Fight": "关卡没开"}, "queue_complete": True}
        self.assertEqual(self.main("--fight", "CE-6"), run_daily.EXIT_NOT_FOUGHT)

    def test_unfinished_day_is_running_while_a_run_is_active(self):
        run_history.record(self.root, DailyAttempt(self.day, "0"), "开始日常，检查版本")
        now = datetime.now(CST)
        active = run_history.launcher_status(self.root, "0", now, sched={}, running=True)
        self.assertEqual(active["days"][-1]["status"], "running")
        self.assertFalse(active["needs_attention"])
        self.assertTrue(self.today()["needs_attention"])

    def test_skipped_fight_is_tried_again_only_after_the_settings_change(self):
        self.progress = {"completed": ["StartUp"], "skipped": {"Fight": "没解锁"}, "queue_complete": True}
        run_daily.run(False, self.attempt(fight_plan="resource"))
        self.modules.clear()
        run_daily.run(False, self.attempt(fight_plan="resource"))
        self.assertEqual(self.modules, [])
        self.progress = {"completed": ["StartUp", "Fight"], "queue_complete": True}
        run_daily.run(False, self.attempt(fight_plan="1-7"))
        self.assertEqual(self.modules, ["maa_update.py", "maa_run.py"])
        self.assertNotIn("skipped", json.loads((self.folder / "success.json").read_text(encoding="utf-8")))

    def test_damaged_success_file_does_not_block_the_day(self):
        self.folder.mkdir(parents=True)
        for content in ("", "\0" * 20):
            with self.subTest(content=content[:1]):
                (self.folder / "success.json").write_text(content, encoding="utf-8")
                run_daily.run(False, self.attempt())
                self.assertTrue(self.today()["today_done"])
                self.assertTrue(self.today()["today_shut_down"])

    def test_only_a_bad_request_is_reported_as_one(self):
        errors = []
        with patch.object(run_daily, "emit_error", side_effect=lambda stage, kind="failure": errors.append((stage, kind))):
            self.assertEqual(self.main("--fight", "nowhere"), 1)
            with patch.object(run_daily, "start_emulator", side_effect=ValueError("empty reply")):
                self.assertEqual(self.main("--award"), 1)
        self.assertEqual(errors, [("Fight", "invalid"), ("Emulator", "failure")])

    def test_status_check_holding_the_lock_for_a_moment_does_not_stop_a_run(self):
        calls = []

        def locking(_fd, mode, _length):
            calls.append(mode)
            if len(calls) == 1:
                raise OSError("held")

        with patch("msvcrt.locking", side_effect=locking), patch.object(run_daily.time, "sleep"):
            with run_daily.single_run():
                pass
        self.assertEqual(len(calls), 3)

    def scheduled(self, codes, **extra):
        waits = []
        with patch("sys.argv", ["run_daily.py"]), patch("sys.executable", extra.get("python", "C/pythonw.exe")), \
                patch.dict("os.environ", {"MAA_LAUNCHER_GUI": extra.get("gui", "")}), \
                patch.object(run_daily.time, "sleep", side_effect=waits.append), \
                patch.object(run_daily, "dispatch_launcher_update") as update, \
                patch.object(run_daily, "game_day", side_effect=extra.get("days", lambda: self.day)), \
                patch.object(run_daily, "main_daily", side_effect=codes) as attempts:
            return run_daily.main(installed=True), attempts.call_count, waits, update.call_count

    def test_scheduled_run_tries_again_after_a_failure(self):
        self.assertEqual(self.scheduled([1, 0]), (0, 2, [900], 1))
        self.assertEqual(self.scheduled([1, 1, 1]), (1, 3, [900, 900], 1))
        for code in (0, 3, run_daily.EXIT_ALREADY_RUNNING):
            self.assertEqual(self.scheduled([code]), (code, 1, [], int(code != run_daily.EXIT_ALREADY_RUNNING)))
        days = iter(["2026-12-24", "2026-12-25"])
        self.assertEqual(self.scheduled([1], days=lambda: next(days)), (1, 1, [900], 1))
        # Started by hand, the player sees the failure and decides.
        self.assertEqual(self.scheduled([1], gui="1"), (1, 1, [], 0))
        self.assertEqual(self.scheduled([1], python="C/python.exe"), (1, 1, [], 0))

    def test_fights_after_midnight_come_last(self):
        for name in ("013000", "210500", "040100"):
            (self.folder / "fights" / name).mkdir(parents=True)
        self.assertEqual([f["id"] for f in run_history.fight_results(self.root, "0", self.day)],
                         ["040100", "210500", "013000"])


class DiagnosticsNameTests(unittest.TestCase):
    def test_short_user_name_is_removed(self):
        for text in ("C:\\Users\\ZHANGS~1\\AppData\\x", "C:/Users/ZHANGS~1/x", '"C:\\\\Users\\\\ZHANGS~1\\\\x"'):
            with self.subTest(text=text):
                clean = diagnostics.sanitize_text(text, username="zhangsan", home="C:/Users/zhangsan")
                self.assertNotIn("ZHANGS", clean)
                self.assertIn("<user>", clean)


if __name__ == "__main__":
    unittest.main()
