import contextlib
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from tests import windows_stand_ins  # noqa: F401
import daily_notifications as notices
import run_daily


class NotificationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name)
        self.attempt = notices.DailyAttempt("2026-11-29", "1", "Tasks")
        sender = patch.object(notices, "show_toast")
        self.send = sender.start()
        self.addCleanup(sender.stop)

    def test_same_problem_once_and_login_after_an_ordinary_failure(self):
        for kind in ("Failure", "Failure", "Login", "Login"):
            notices.notify_once(self.state, self.attempt, kind)
        self.assertEqual([c.args[0] for c in self.send.call_args_list], ["Failure", "Login"])
        next_instance = notices.DailyAttempt(self.attempt.day, "2", "Tasks")
        next_day = notices.DailyAttempt("2026-11-30", "1", "Tasks")
        for attempt in (next_instance, next_day):
            notices.notify_once(self.state, attempt, "Login")
        self.assertEqual(self.send.call_count, 4)

        notices.clear_resolved(self.state, self.attempt)
        notices.clear_resolved(self.state, self.attempt)
        self.send.assert_called_with("Clear", self.attempt)
        self.assertEqual(self.send.call_count, 5)
        self.assertTrue(any(notices.notification_folder(self.state, next_instance).iterdir()))
        self.assertTrue(any(notices.notification_folder(self.state, next_day).iterdir()))

    def test_notification_failure_can_retry(self):
        self.send.side_effect = [subprocess.CalledProcessError(2, "notifier"), None]
        with self.assertLogs("maa.daily", level="WARNING"):
            notices.notify_once(self.state, self.attempt, "Login")
        notices.notify_once(self.state, self.attempt, "Login")
        notices.notify_once(self.state, self.attempt, "Login")
        self.assertEqual(self.send.call_count, 2)

    def invoke(self, error=None, *, check=False, locked=False):
        @contextlib.contextmanager
        def lease():
            if locked:
                raise run_daily.AlreadyRunning("busy")
            yield

        def run(is_check, attempt):
            self.assertEqual(is_check, check)
            attempt.instance, attempt.stage = "1", "StartUp"
            if error is not None:
                raise error

        with patch.object(run_daily, "STATE", self.state), patch.object(run_daily, "single_run", lease), \
                patch.object(run_daily, "run", run), patch.object(run_daily, "configure_logging"), \
                patch.object(run_daily, "LOG"), patch.object(run_daily.sys, "argv", ["run_daily"] + (["--check"] if check else [])):
            return run_daily.main()

    def test_routine_outcomes(self):
        self.assertEqual(self.invoke(), 0)
        self.assertEqual(self.invoke(ValueError("bad setup"), check=True), 1)
        self.assertEqual(self.invoke(locked=True), 75)
        self.send.assert_not_called()
        self.assertEqual(self.invoke(RuntimeError("home screen unavailable")), 1)
        self.assertEqual(self.invoke(run_daily.LoginRequired("verification required")), 3)
        self.assertEqual(self.invoke(), 0)
        self.assertEqual([c.args[0] for c in self.send.call_args_list], ["Failure", "Login", "Clear"])

    def test_worker_only_signals_login_with_a_dedicated_result(self):
        worker = MagicMock()
        worker.__enter__.return_value = worker
        worker.wait.return_value = worker.returncode = 3
        with patch.object(run_daily.subprocess, "Popen", return_value=worker):
            with self.assertRaises(run_daily.LoginRequired):
                run_daily.run_module("maa_run.py", [], self.attempt)
            with self.assertRaises(RuntimeError):
                run_daily.run_module("maa_update.py", [])
            worker.wait.return_value = worker.returncode = 1
            worker.stdout = ["FAILED Fight: auto-deploy repeatedly failed\n"]
            with self.assertRaises(RuntimeError):
                run_daily.run_module("maa_run.py", [], self.attempt)
        self.assertEqual(self.attempt.stage, "Fight")


class AlreadyRunningExitCodeTests(unittest.TestCase):
    def test_launcher_and_run_daily_agree_on_75(self):
        # 2 belongs to argparse / startup errors; the launcher must not read it as "already running".
        self.assertEqual(run_daily.EXIT_ALREADY_RUNNING, 75)
        source = (Path(__file__).resolve().parents[1] / "windows" / "LauncherWindow.cs").read_text(encoding="utf-8")
        self.assertIn("AlreadyRunningExit = 75", source)
        self.assertNotIn("ExitCode == 2", source)
