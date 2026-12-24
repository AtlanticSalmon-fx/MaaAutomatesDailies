from datetime import datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import maa_update
import run_daily as daily
from maa_config import Settings
from run_history import CST, day_report, record, report, schedule_status


class DailyReliabilityTests(unittest.TestCase):
    def test_known_player_can_temporarily_disappear_during_cold_boot(self):
        settings = Settings(Path("maa"), Path("mumu"), "1")
        missing = daily.CommandError("mumu-cli", 1, '{"errcode":-200,"errmsg":"player index not found"}')
        starting = {"index": 1, "is_process_started": False}
        ready = {"index": 1, "is_android_started": True, "adb_port": 16416}
        with patch.object(daily, "mumu_command", side_effect=[starting, {}, missing, ready]) as cli, \
                patch.object(daily, "output", side_effect=["connected", "1"]), patch.object(daily.time, "sleep"):
            self.assertEqual(daily.start_emulator(settings)[1], "127.0.0.1:16416")
            self.assertEqual(cli.call_args_list[1].args[1:], ("control", "-v", "1", "launch"))
        with patch.object(daily, "mumu_command", side_effect=missing) as cli, self.assertRaises(daily.CommandError):
            daily.start_emulator(settings)
        self.assertEqual(cli.call_count, 1)

    def test_recovery_uses_same_checkpoint_and_retries_once(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = Settings(root, root, "3")
            attempt = daily.DailyAttempt(daily.game_day(), settings=settings)
            device = (root / "adb.exe", "127.0.0.1:16416")
            fault = daily.DeviceConnectionError("lost connection")
            with patch.object(daily, "STATE", root), patch.object(daily, "run_module", side_effect=[None, fault, fault]) as run, \
                    patch.object(daily, "start_emulator", return_value=device) as boot, \
                    patch.object(daily, "ensure_game", return_value={"action":"current","resource_version":"v1"}), \
                    patch.object(daily, "verify_resources"), patch.object(daily, "open_game"), patch.object(daily, "ensure_idle"), \
                    self.assertRaises(daily.DeviceConnectionError):
                daily.run(False, attempt)
            self.assertEqual(boot.call_count, 2)
            boot.assert_called_with(settings, restart=True)
            self.assertEqual(run.call_args_list[1].args[1] + ["--touch-mode", "adb"], run.call_args_list[2].args[1])
            self.assertEqual(attempt.stage, "Device")

    def test_rate_limit_uses_digest_for_the_exact_release_asset(self):
        name = "MAA-v6.2.0-win-x64.zip"
        digest = "sha256:" + "c" * 64
        url = "https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/download/v6.2.0/" + name
        data = {"details":{"tag_name":"v6.2.0","draft":False,"prerelease":False,
                           "assets":[{"name":name,"browser_download_url":url,"size":10}]}}
        html = f'<clipboard-copy aria-label="Copy to clipboard digest for {name}" value="{digest}"></clipboard-copy>'
        responses = [HTTPError("https://api.github.com", 403, "rate limit", {}, None), json.dumps(data), html.encode()]
        self.addCleanup(responses[0].close)
        # The GitHub fallback is under test, not the mirror manifest.
        no_mirror = patch.object(maa_update, "fetch_verified_manifest", return_value=None)
        no_mirror.start()
        self.addCleanup(no_mirror.stop)
        with patch.object(maa_update, "remote", side_effect=responses):
            self.assertEqual(maa_update.release_info()[1]["digest"], digest)
        with patch.object(maa_update, "remote", side_effect=responses[:2] + [html.replace(name, "other.zip").encode()]), \
                self.assertRaises(ValueError):
            maa_update.release_info()

    def test_history_keeps_instances_separate_and_handles_missing_days(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            day = "2026-12-04"
            folder = state / "runs/mumu-1" / day
            folder.mkdir(parents=True)
            record(state, daily.DailyAttempt(day, "2"), "等待登录")
            self.assertEqual(day_report(state, "2", day)[1][0][9:], " 等待登录")
            self.assertIn("暂无运行记录", day_report(state, "1", day)[0])
            (folder / "success.json").write_text('{"finished_at":"2026-12-04T06:10:05+08:00"}')
            self.assertIn("06:10:05 已完成日常，关停待确认", day_report(state, "1", day)[0])
            result = report(state, "1", datetime(2026, 12, 6, 3, 59, tzinfo=CST))
            self.assertEqual(result["summary"], "2026-12-05  暂无运行记录")

    def test_schedule_distinguishes_not_yet_due_from_no_run_after_due(self):
        app = Path.cwd()
        later = datetime(2026, 12, 5, 4, 15, tzinfo=CST)
        earlier = later.replace(minute=5)
        start = later.replace(minute=10).astimezone().isoformat()
        xml = f"""<?xml version="1.0" encoding="UTF-16"?>
        <Task><Actions><Exec><WorkingDirectory>{app}</WorkingDirectory></Exec></Actions>
        <Triggers><CalendarTrigger><StartBoundary>{start}</StartBoundary><ScheduleByDay/>
        </CalendarTrigger></Triggers><Settings><Enabled>true</Enabled></Settings></Task>"""
        self.assertIn("未到计划时间", schedule_status(xml.encode("utf-8"), app, earlier))
        self.assertIn("已过计划时间", schedule_status(xml.encode("utf-16"), app, later))
        self.assertIn("暂停", schedule_status(xml.replace("true","false"), app, later))
        self.assertEqual(schedule_status(xml, app / "different", later), "")
