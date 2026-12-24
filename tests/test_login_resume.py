import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tests import windows_stand_ins  # noqa: F401
import daily_notifications as notices
import login_ticket
import maa_run
import run_daily as daily
from maa_config import Settings


class LoginResumeTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.maa, self.mumu = self.root / "maa", self.root / "mumu"
        self.maa.mkdir()
        self.mumu.mkdir()
        self.profile = self.root / "daily_tasks.json"
        self.profile.write_text('{"StartUp": {}, "Award": {}}', encoding="utf-8")
        self.day = "2026-11-29"
        self.settings = Settings(self.maa, self.mumu, "3")
        # A different instance is currently selected in the GUI.
        self.mock(daily, "load_config", return_value=Settings(self.maa, self.mumu, "8"))
        self.day_mock = self.mock(daily, "game_day", return_value=self.day)
        self.mock(daily, "STATE", self.state)
        self.mock(daily, "ROOT", self.root)
        self.mock(login_ticket, "PROFILE", self.profile)
        self.token = login_ticket.issue_ticket(self.state, self.day, self.settings)
        self.reminder = (self.day, "3", self.token)
        self.folder = notices.notification_folder(self.state, notices.DailyAttempt(self.day, "3"))
        self.sent = self.folder / "login.sent"
        self.sent.write_text(self.token, encoding="ascii")
        self.toast = self.mock(notices, "show_toast")
        self.mock(daily, "configure_logging")
        self.emulator = self.mock(daily, "start_emulator", return_value=(self.mumu / "adb.exe", "127.0.0.1:16384"))
        self.window = self.mock(daily, "mumu_command")
        self.foreground = self.mock(daily, "bring_game_to_front")
        self.probe = self.mock(daily, "probe_home")
        self.mock(daily.time, "sleep")
        self.daily_queue = daily.run
        self.run = self.mock(daily, "run")

    def mock(self, obj, name, *args, **kwargs):
        p = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def click(self, reminder=None):
        argv = ["run_daily", "--resume-login", *(reminder or self.reminder)]
        with patch.object(daily.sys, "argv", argv):
            return daily.main(installed=True)

    def test_waits_for_stable_home_then_resumes_original_instance_under_daily_lock(self):
        seen = []

        def frame(*args):
            with self.assertRaises(daily.AlreadyRunning), daily.single_run():
                self.fail("The scheduled task acquired the daily lock during login")
            if not seen:
                self.assertEqual(self.click(), daily.EXIT_ALREADY_RUNNING)  # Second activation during the wait.
            seen.append(True)
            return len(seen) in (2, 4, 5)

        self.probe.side_effect = frame
        checkpoint = self.folder.parent / "tasks.json"
        checkpoint.write_text('{"completed":["Recruit"]}', encoding="utf-8")

        def resume(check, attempt, *, profile_digest):
            self.assertEqual(len(seen), 5)
            self.assertFalse(check)
            self.assertEqual((attempt.day, attempt.instance, attempt.settings),
                             (self.day, "3", self.settings))
            self.assertEqual(profile_digest, hashlib.sha256(self.profile.read_bytes()).hexdigest())
            self.assertEqual(json.loads(checkpoint.read_text())["completed"], ["Recruit"])
            with self.assertRaises(daily.AlreadyRunning), daily.single_run():
                self.fail("The daily lock was released between recognition and the queue")
            (self.folder.parent / "success.json").write_text("{}", encoding="utf-8")

        self.run.side_effect = resume
        self.assertEqual(self.click(), 0)
        self.assertEqual(self.click(), 0)  # A stale copy after success.
        self.emulator.assert_called_once_with(self.settings)
        self.window.assert_called_once_with(self.mumu, "control", "-v", "3", "show_window")
        self.foreground.assert_called_once_with(*self.emulator.return_value)
        self.run.assert_called_once()
        self.assertEqual([call.args[0] for call in self.toast.call_args_list], ["Clear"])

    def test_expired_wrong_or_tampered_link_never_opens_a_window(self):
        for reminder in [(self.day, "8", self.token), ("2026-11-28", "3", self.token),
                         (self.day, "../3", self.token), (self.day, "3", "1" * 32)]:
            self.assertEqual(self.click(reminder), 0)
        self.profile.write_text('{"StartUp": {}}', encoding="utf-8")
        self.assertEqual(self.click(), 0)
        self.emulator.assert_not_called()
        self.run.assert_not_called()
        self.toast.assert_not_called()

    def test_daily_worker_receives_the_original_checkpoint_and_shuts_down_target(self):
        self.probe.return_value = True
        self.run.side_effect = self.daily_queue
        checkpoint = self.folder.parent / "tasks.json"
        checkpoint.write_text('{"completed":["StartUp"]}', encoding="utf-8")

        def worker(script, args, attempt=None, *, note=None):
            if script == "maa_update.py":
                self.assertEqual(args, ["--install", self.maa])
                return
            self.assertEqual(script, "maa_run.py")
            self.assertEqual(args[args.index("--checkpoint") + 1], checkpoint)
            self.assertEqual(args[args.index("--serial") + 1], self.emulator.return_value[1])
            self.assertEqual(args[args.index("--expected-profile-sha256") + 1],
                             hashlib.sha256(self.profile.read_bytes()).hexdigest())
            progress = json.loads(checkpoint.read_text())
            self.assertEqual(progress["completed"], ["StartUp"])
            progress["completed"].append("Award")
            progress["queue_complete"] = True
            checkpoint.write_text(json.dumps(progress))

        self.mock(daily, "run_module", side_effect=worker)
        self.mock(daily, "ensure_idle")
        self.mock(daily, "ensure_game", return_value={"action": "current", "resource_version": "v1"})
        self.mock(daily, "verify_resources", return_value="v1")
        self.mock(daily, "open_game")
        self.mock(daily, "core_version", return_value="test")
        shutdown = self.mock(daily, "shutdown_emulator", return_value="closed")
        self.assertEqual(self.click(), 0)
        self.assertEqual(self.click(), 0)
        shutdown.assert_called_once_with(self.settings)
        success = json.loads((self.folder.parent / "success.json").read_text())
        self.assertEqual(success["completed"], ["StartUp", "Award"])
        self.assertTrue(success["shutdown_finished_at"])

    def test_game_day_changes_during_probe(self):
        def rollover(*args):
            self.day_mock.return_value = "2026-11-30"
            return True
        self.probe.side_effect = rollover
        self.assertEqual(self.click(), 0)
        self.run.assert_not_called()
        self.toast.assert_not_called()

    def test_profile_edit_while_updating_cannot_run_the_changed_queue(self):
        digest = hashlib.sha256(self.profile.read_bytes()).hexdigest()
        self.profile.write_text('{"StartUp": {}, "Fight": {}}', encoding="utf-8")
        args = SimpleNamespace(maa_dir=self.maa, tasks=self.profile, expected_profile_sha256=digest)
        with self.assertRaisesRegex(ValueError, "profile changed"):
            maa_run.run(args)

    def test_timeout_replaces_dismissed_login_notification_and_can_be_retried(self):
        with patch.object(daily, "LOGIN_WAIT_SECONDS", 0):
            self.assertEqual(self.click(), 3)
        self.run.assert_not_called()
        self.toast.assert_called_once()
        self.assertEqual((self.toast.call_args.args[0], self.toast.call_args.args[2]),
                         ("Login", self.token))
        self.assertEqual(self.sent.read_text(), self.token)
        self.probe.return_value = True
        self.assertEqual(self.click(), 0)
        self.run.assert_called_once()

    def test_portrait_verification_is_classified_before_maa_connects(self):
        with patch.object(daily.time, "monotonic", side_effect=[0, 0, 91]), \
                patch.object(daily, "adb_command", return_value="cur=720x1280"), \
                patch.object(daily, "needs_official_login", return_value=True), \
                self.assertRaises(daily.LoginRequired):
            daily.open_game(*self.emulator.return_value)

    def test_old_login_marker_replaced_once_without_duplicate_toast_on_retry(self):
        attempt = notices.DailyAttempt(self.day, "3", "StartUp", self.settings)
        self.sent.write_text("", encoding="ascii")
        notices.notify_once(self.state, attempt, "Login", self.token)
        notices.notify_once(self.state, attempt, "Login", self.token)
        self.toast.assert_called_once_with("Login", attempt, self.token)

    def test_manual_fallback_is_only_replaced_after_registered_route_recovers(self):
        self.sent.unlink()
        attempt = notices.DailyAttempt(self.day, "3", "StartUp", self.settings)
        fallback = subprocess.CalledProcessError(4, "notify-daily")
        self.toast.side_effect = [fallback, fallback, None]
        for _ in range(4):
            notices.notify_once(self.state, attempt, "Login", self.token)
        self.assertEqual(len(self.toast.call_args_list), 3)
        self.assertEqual([call.kwargs for call in self.toast.call_args_list],
                         [{}, {"fallback_shown": True}, {"fallback_shown": True}])
        self.assertEqual(self.sent.read_text(), self.token)
