import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests import windows_stand_ins  # noqa: F401
import maa_run
import run_daily
import run_history
import setup_tools

CST = timezone(timedelta(hours=8))


class ResolutionRepairTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mumu = Path(self.tmp.name) / "mumu"
        self.mumu.mkdir()
        (self.mumu / "mumu-cli.exe").write_text("", encoding="ascii")
        (self.mumu / "adb.exe").write_text("", encoding="ascii")

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_and_check_resolution(self):
        with mock.patch.object(setup_tools, "mumu_setup_command", return_value={
            "resolution_mode": "custom", "resolution_width.custom": 1920, "resolution_height.custom": 1080
        }):
            res = setup_tools.check_resolution(str(self.mumu), "0")
        self.assertTrue(res["ok"])
        self.assertEqual((res["width"], res["height"]), (1920, 1080))

        with mock.patch.object(setup_tools, "mumu_setup_command", return_value={
            "resolution_mode": "tablet.1280x720"
        }):
            res2 = setup_tools.check_resolution(str(self.mumu), "0")
        self.assertFalse(res2["ok"])
        self.assertEqual((res2["width"], res2["height"]), (1280, 720))

    def test_fix_resolution_applies_and_restarts_if_running(self):
        calls = []

        def fake_cmd(_dir, *args, **_kwargs):
            calls.append(args)
            if args[0] == "setting" and "-val" in args:
                return {}
            if args[0] == "setting":
                return {"resolution_mode": "custom", "resolution_width.custom": "1920", "resolution_height.custom": "1080"}
            if args[0] == "info":
                return {"0": {"is_process_started": True, "is_android_started": True}}
            if args[0] == "control":
                return {}
            raise AssertionError(f"Unexpected call: {args}")

        with mock.patch.object(setup_tools, "mumu_setup_command", side_effect=fake_cmd):
            res = setup_tools.fix_resolution(str(self.mumu), "0")
        self.assertTrue(res["ok"])
        self.assertTrue(res["restarted"])
        self.assertTrue(any(c[0] == "control" and "restart" in c for c in calls))

    def test_open_game_raises_resolution_mismatch_error(self):
        with mock.patch.object(run_daily, "bring_game_to_front"), \
             mock.patch.object(run_daily, "adb_command", return_value="cur=1280x800"), \
             mock.patch.object(run_daily, "needs_official_login", return_value=False):
            with self.assertRaises(run_daily.ResolutionMismatchError):
                run_daily.open_game(Path("adb.exe"), "127.0.0.1:16384")

    def test_messages_json_has_resolution_entry(self):
        msgs = json.loads((Path(__file__).resolve().parent.parent / "messages.json").read_text(encoding="utf-8"))
        self.assertIn("Resolution", msgs)
        self.assertEqual(msgs["Resolution"]["action"], "fix_resolution")
        self.assertIn("分辨率", msgs["Resolution"]["title"])


class FightAutoDowngradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.maa_dir = self.root / "maa"
        (self.maa_dir / "Python").mkdir(parents=True)
        self.tasks_path = self.root / "daily_tasks.json"
        self.tasks_path.write_text(json.dumps({
            "StartUp": {}, "Fight": {"stage": "1-7"}, "Infrast": {}, "Award": {}
        }), encoding="utf-8")
        self.checkpoint = self.root / "tasks.json"
        self.core_log = self.root / "core"

    def tearDown(self):
        self.tmp.cleanup()

    def _run_with_events(self, script_events):
        class FakeAsst:
            CallBackType = staticmethod(lambda fn: fn)

            @staticmethod
            def load(**_kwargs):
                return True

            def __init__(self, callback):
                self.callback = callback
                self.tasks = []

            def set_instance_option(self, *_args):
                return True

            def connect(self, *_args):
                return True

            def append_task(self, name, _params):
                tid = len(self.tasks) + 1
                self.tasks.append((tid, name))
                return tid

            def start(self):
                id_by_name = {name: tid for tid, name in self.tasks}
                for code, payload in script_events:
                    body = dict(payload)
                    if "task_name" in body:
                        body["taskid"] = id_by_name[body.pop("task_name")]
                    self.callback(code, json.dumps(body), None)
                return True

            def running(self):
                return False

            def stop(self):
                return True

        fake_asst_pkg = types.ModuleType("asst")
        fake_asst_mod = types.ModuleType("asst.asst")
        fake_asst_mod.Asst = FakeAsst
        fake_utils_mod = types.ModuleType("asst.utils")
        fake_utils_mod.InstanceOptionType = types.SimpleNamespace(touch_type=2)

        args = argparse.Namespace(
            maa_dir=self.maa_dir, adb=self.root / "adb.exe", serial="127.0.0.1:16384",
            tasks=self.tasks_path, expected_profile_sha256=None, client_type="Official",
            touch_mode="minitouch", checkpoint=self.checkpoint, core_log_dir=self.core_log,
            check=False,
        )
        with mock.patch.dict(sys.modules, {
            "asst": fake_asst_pkg, "asst.asst": fake_asst_mod, "asst.utils": fake_utils_mod
        }), mock.patch.object(maa_run, "emit"), mock.patch.object(os, "chdir"):
            maa_run.run(args)

    def test_skippable_fight_failure_before_battle_completes_remaining_tasks(self):
        self.tasks_path.write_text(json.dumps({
            "StartUp": {}, "Fight": {"stage": "CE-6"}, "Infrast": {}, "Award": {}
        }), encoding="utf-8")
        events = [
            (10001, {"task_name": "StartUp"}),
            (10002, {"task_name": "StartUp"}),
            (10001, {"task_name": "Fight"}),
            (10000, {"task_name": "Fight", "taskchain": "Fight"}),
            (10001, {"task_name": "Infrast"}),
            (10002, {"task_name": "Infrast"}),
            (10001, {"task_name": "Award"}),
            (10002, {"task_name": "Award"}),
            (3, {}),
        ]
        self._run_with_events(events)
        saved = json.loads(self.checkpoint.read_text(encoding="utf-8"))
        self.assertTrue(saved["queue_complete"])
        self.assertEqual(set(saved["completed"]), {"StartUp", "Infrast", "Award"})
        self.assertEqual(saved["skipped"], {"Fight": "CE-6 尚未解锁或还不能代理指挥，今天跳过了作战"})

    def test_auto_deploy_failure_after_entering_battle_is_not_skipped(self):
        events = [
            (10001, {"task_name": "StartUp"}),
            (10002, {"task_name": "StartUp"}),
            (10001, {"task_name": "Fight"}),
            (20001, {"taskchain": "Fight", "subtask": "ProcessTask", "details": {"task": "StartButton2"}}),
            (20001, {"taskchain": "Fight", "subtask": "ProcessTask", "details": {"task": "FightMissionFailedAndStop"}}),
            (10002, {"task_name": "Fight"}),
            (10001, {"task_name": "Infrast"}),
            (10002, {"task_name": "Infrast"}),
            (10001, {"task_name": "Award"}),
            (10002, {"task_name": "Award"}),
            (3, {}),
        ]
        with self.assertRaises(RuntimeError) as ctx:
            self._run_with_events(events)
        self.assertIn("Fight", str(ctx.exception))

    def test_task_chain_error_after_entering_battle_is_not_skipped(self):
        events = [
            (10001, {"task_name": "StartUp"}),
            (10002, {"task_name": "StartUp"}),
            (10001, {"task_name": "Fight"}),
            (20001, {"taskchain": "Fight", "subtask": "ProcessTask", "details": {"task": "StartButton2"}}),
            (10000, {"task_name": "Fight", "taskchain": "Fight"}),
            (10001, {"task_name": "Infrast"}),
            (10002, {"task_name": "Infrast"}),
            (10001, {"task_name": "Award"}),
            (10002, {"task_name": "Award"}),
            (3, {}),
        ]
        with self.assertRaises(RuntimeError) as ctx:
            self._run_with_events(events)
        self.assertIn("Fight", str(ctx.exception))

    def test_offline_fight_failure_is_not_downgraded(self):
        events = [
            (10001, {"task_name": "StartUp"}),
            (10002, {"task_name": "StartUp"}),
            (10001, {"task_name": "Fight"}),
            (20001, {"taskchain": "Fight", "subtask": "ProcessTask", "details": {"task": "OfflineConfirmAfterBattle"}}),
            (10002, {"task_name": "Fight"}),
            (10001, {"task_name": "Infrast"}),
            (10002, {"task_name": "Infrast"}),
            (10001, {"task_name": "Award"}),
            (10002, {"task_name": "Award"}),
            (3, {}),
        ]
        with self.assertRaises(RuntimeError) as ctx:
            self._run_with_events(events)
        self.assertIn("Fight", str(ctx.exception))

    def test_run_history_marks_partial_completion_with_warning(self):
        state = self.root / "state"
        now = datetime(2026, 6, 1, 13, 0, 0, tzinfo=CST)
        day = "2026-06-01"
        folder = state / "runs" / "mumu-0" / day
        folder.mkdir(parents=True)
        reason = "1-7 尚未解锁或还不能代理指挥，今天跳过了作战"
        (folder / "success.json").write_text(json.dumps({
            "finished_at": "2026-06-01T12:41:00+08:00",
            "game_day": day,
            "completed": ["StartUp", "Infrast", "Award"],
            "skipped": {"Fight": reason},
        }, ensure_ascii=False), encoding="utf-8")

        status = run_history.launcher_status(
            state, "0", now,
            sched={"registered": True, "enabled": True, "time": "12:30", "due": "overdue", "status": ""},
            running=False,
        )
        self.assertTrue(status["today_done"])
        self.assertFalse(status["needs_attention"])
        self.assertEqual(status["today_warning"], reason)
        self.assertEqual(status["days"][-1]["status"], "done_partial")
        self.assertIn("⚠", status["summary"])
        self.assertIn(reason, status["report"])


import os

if __name__ == "__main__":
    unittest.main()
