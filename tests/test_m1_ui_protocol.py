from datetime import datetime
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch
import zipfile

import diagnostics
from tests import windows_stand_ins  # noqa: F401
import mad_progress
import run_daily
from run_history import CST, launcher_status, schedule_info


ROOT = Path(__file__).resolve().parent.parent


class ProgressProtocolTests(unittest.TestCase):
    def test_emits_only_when_gui_env_is_set(self):
        buf = io.StringIO()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAA_LAUNCHER_GUI", None)
            mad_progress.emit_progress("game", "正在下载游戏", done=100, total=500, unit="MB", stream=buf)
        self.assertEqual(buf.getvalue(), "")

        with patch.dict(os.environ, {"MAA_LAUNCHER_GUI": "1"}, clear=False):
            mad_progress.emit_progress("game", "正在下载游戏", done=320, total=1800, unit="MB", stream=buf)
            mad_progress.emit_progress("daily", "正在做：基建", index=3, count=6, stream=buf)
            mad_progress.emit_error("Fight", kind="failure", stream=buf)

        lines = buf.getvalue().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(all(line.startswith("@@MAD ") for line in lines))
        first = json.loads(lines[0][len("@@MAD "):])
        self.assertEqual(first, {"step": "game", "label": "正在下载游戏", "done": 320, "total": 1800, "unit": "MB"})
        second = json.loads(lines[1][len("@@MAD "):])
        self.assertEqual(second, {"step": "daily", "label": "正在做：基建", "index": 3, "count": 6})
        third = json.loads(lines[2][len("@@MAD "):])
        self.assertEqual(third, {"event": "error", "stage": "Fight", "kind": "failure"})

    def test_rejects_unknown_step_and_omits_unknown_total(self):
        with self.assertRaises(ValueError):
            mad_progress.emit_progress("invalid_step", "test")
        buf = io.StringIO()
        with patch.dict(os.environ, {"MAA_LAUNCHER_GUI": "1"}, clear=False):
            mad_progress.emit_progress("game", "正在下载游戏", done=50, total=0, unit="MB", stream=buf)
        parsed = json.loads(buf.getvalue().strip()[len("@@MAD "):])
        self.assertNotIn("total", parsed)
        self.assertEqual(parsed["done"], 50)

    def test_active_run_persistence_lifecycle(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            mad_progress.emit_progress("mumu", "正在启动模拟器", state_dir=state, persist=True, stream=io.StringIO())
            saved = mad_progress.read_active_run(state_dir=state)
            self.assertIsNotNone(saved)
            self.assertEqual(saved["step"], "mumu")
            self.assertEqual(saved["label"], "正在启动模拟器")
            mad_progress.clear_active_run(state_dir=state)
            self.assertIsNone(mad_progress.read_active_run(state_dir=state))

    def test_run_module_forwards_mad_progress_without_logging(self):
        worker = MagicMock()
        worker.__enter__.return_value = worker
        worker.wait.return_value = worker.returncode = 0
        worker.stdout = ['@@MAD {"step":"daily","label":"正在做：基建","index":3,"count":6}\n', "START Infrast\n"]
        stderr_buf = io.StringIO()
        with patch.dict(os.environ, {"MAA_LAUNCHER_GUI": "1"}, clear=False), \
                patch.object(run_daily.subprocess, "Popen", return_value=worker), \
                patch.object(run_daily.sys, "stderr", stderr_buf), \
                patch.object(run_daily, "LOG") as mock_log:
            run_daily.run_module("maa_run.py", [])
        self.assertIn('@@MAD {"step":"daily"', stderr_buf.getvalue())
        logged = [call.args[1] for call in mock_log.info.call_args_list]
        self.assertEqual(logged, ["START Infrast"])


class SharedMessagesTests(unittest.TestCase):
    def test_messages_catalog_covers_all_stages_without_jargon(self):
        catalog = json.loads((ROOT / "messages.json").read_text(encoding="utf-8"))
        required = {
            "Config", "Maa", "MumuInstall", "Emulator", "Device", "Game", "Home",
            "StartUp", "Tasks", "Resources", "Shutdown", "Fight", "Recruit",
            "Infrast", "Mall", "Award", "Visit", "Login", "Network", "Unknown",
        }
        self.assertTrue(required.issubset(catalog.keys()))
        forbidden = ("ADB", "MaaCore", "SHA-256", "实例编号")
        for stage, entry in catalog.items():
            self.assertTrue(entry.get("title"), f"{stage} missing title")
            self.assertTrue(entry.get("advice"), f"{stage} missing advice")
            self.assertIn(entry.get("action"), ("retry", "open_emulator", "login", "fix_resolution"))
            combined = entry["title"] + " " + entry["advice"]
            for term in forbidden:
                self.assertNotIn(term.lower(), combined.lower(), f"{stage} leaked jargon {term}")


class LauncherStatusTests(unittest.TestCase):
    def test_launcher_status_checkin_order_and_attention_states(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)
            now = datetime(2026, 12, 5, 11, 0, tzinfo=CST)  # game day 2026-12-05
            # 2026-12-03 done
            done_dir = state / "runs/mumu-0/2026-12-03"
            done_dir.mkdir(parents=True)
            (done_dir / "success.json").write_text('{"finished_at":"2026-12-03T12:41:00+08:00"}', encoding="utf-8")
            # 2026-12-05 failed during Fight
            today_dir = state / "runs/mumu-0/2026-12-05"
            today_dir.mkdir(parents=True)
            (today_dir / "last_failure.json").write_text(
                '{"stage":"Fight","kind":"failure","updated_at":"2026-12-05T10:30:00+08:00"}', encoding="utf-8"
            )
            sched = {"registered": True, "enabled": True, "time": "12:30", "due": "upcoming", "status": "未到计划时间 12:30（本地）"}
            st = launcher_status(state, "0", now, sched=sched, running=False)
            self.assertEqual(len(st["days"]), 7)
            self.assertEqual(st["days"][0]["day"], "2026-11-29")
            self.assertEqual(st["days"][-1]["day"], "2026-12-05")
            self.assertEqual(st["days"][4]["status"], "done")
            self.assertEqual(st["days"][4]["finished_at"], "12:41")
            self.assertFalse(st["today_done"])
            self.assertTrue(st["needs_attention"])
            self.assertEqual(st["failure_stage"], "Fight")
            self.assertEqual(st["failure_kind"], "failure")

            # Once today succeeds, needs_attention clears
            (today_dir / "success.json").write_text('{"finished_at":"2026-12-05T12:41:00+08:00"}', encoding="utf-8")
            st2 = launcher_status(state, "0", now, sched=sched, running=False)
            self.assertTrue(st2["today_done"])
            self.assertEqual(st2["today_finished_at"], "12:41")
            self.assertFalse(st2["needs_attention"])

    def test_schedule_info_extracts_enabled_and_time(self):
        app = Path.cwd()
        later = datetime(2026, 12, 5, 13, 0, tzinfo=CST)
        earlier = datetime(2026, 12, 5, 11, 0, tzinfo=CST)
        start = datetime(2026, 12, 5, 12, 30, tzinfo=CST).astimezone().isoformat()
        xml = f"""<?xml version="1.0" encoding="UTF-16"?>
        <Task><Actions><Exec><WorkingDirectory>{app}</WorkingDirectory></Exec></Actions>
        <Triggers><CalendarTrigger><StartBoundary>{start}</StartBoundary><ScheduleByDay/>
        </CalendarTrigger></Triggers><Settings><Enabled>true</Enabled></Settings></Task>"""
        info_early = schedule_info(xml, app, earlier)
        self.assertTrue(info_early["registered"])
        self.assertTrue(info_early["enabled"])
        self.assertEqual(info_early["due"], "upcoming")
        info_late = schedule_info(xml, app, later)
        self.assertEqual(info_late["due"], "overdue")


class DiagnosticsExportTests(unittest.TestCase):
    def test_export_diagnostics_packages_files_and_sanitizes_username(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            app = root / "app"
            desktop = root / "Desktop"
            (state / "logs").mkdir(parents=True)
            (state / "runs/mumu-0/2026-12-05").mkdir(parents=True)
            (state / "runs/mumu-0/2026-11-01").mkdir(parents=True)  # older than 7 days
            app.mkdir(parents=True)

            secret_user = "AliceSecret99"
            (state / "logs/2026-12-05.log").write_text(
                f"Using C:\\Users\\{secret_user}\\AppData\\Local\\MAA-Daily\\logs\n", encoding="utf-8"
            )
            (state / "logs/2026-12-04.log").write_text(
                f"Yesterday path /Users/{secret_user}/Downloads\n", encoding="utf-8"
            )
            (state / "logs/2026-12-01.log").write_text("too old log\n", encoding="utf-8")
            (state / "core/debug").mkdir(parents=True)
            (state / "core/debug/asst.log").write_text(
                "old line that falls outside the tail\n" + "x" * 100 + "\n"
                + f"[Roguelike] screen C:\\Users\\{secret_user}\\MAA BlackFlow@Roguelike@Begin\n",
                encoding="utf-8",
            )
            (state / "logs/launcher.log").write_text(
                f"2026-12-05 13:59:00  退出码 1。C:\\Users\\{secret_user}\\MAA\\MAA.exe failed\n", encoding="utf-8"
            )
            (state / "runs/mumu-0/2026-12-05/history.jsonl").write_text(
                f'["2026-12-05T12:00:00+08:00","C:\\\\Users\\\\{secret_user}\\\\MAA"]\n', encoding="utf-8"
            )
            (state / "runs/mumu-0/2026-12-05/notifications").mkdir(parents=True)
            (state / "runs/mumu-0/2026-12-05/notifications/login-ticket.json").write_text(
                '{"token":"secret-token-12345"}', encoding="utf-8"
            )
            (state / "runs/mumu-0/2026-12-05/notifications/login.sent").write_text("", encoding="utf-8")
            (state / "runs/mumu-0/2026-12-05/resume.lock").write_text("", encoding="utf-8")
            (state / "runs/mumu-0/2026-12-05/tasks.tmp").write_text("{}", encoding="utf-8")
            (state / "runs/mumu-0/2026-11-01/history.jsonl").write_text("old run\n", encoding="utf-8")
            (app / "config.local.json").write_text(
                json.dumps({"maa_dir": f"C:\\Users\\{secret_user}\\MAA", "instance": 0}), encoding="utf-8"
            )
            (app / "daily_tasks.json").write_text('{"StartUp":{}}', encoding="utf-8")

            now = datetime(2026, 12, 5, 14, 0, tzinfo=CST)
            tail = patch.object(diagnostics, "CORE_LOG_TAIL_BYTES", 120)
            tail.start()
            self.addCleanup(tail.stop)
            archive = diagnostics.export_diagnostics(
                output_dir=desktop, state_dir=state, app_dir=app,
                launcher_version="0.14.1", now=now, username=secret_user, home=Path(f"C:/Users/{secret_user}")
            )
            self.assertTrue(archive.is_file())
            with zipfile.ZipFile(archive, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("system_info.json", names)
                self.assertIn("logs/2026-12-05.log", names)
                self.assertIn("logs/2026-12-04.log", names)
                self.assertNotIn("logs/2026-12-01.log", names)
                self.assertIn("runs/mumu-0/2026-12-05/history.jsonl", names)
                self.assertNotIn("runs/mumu-0/2026-11-01/history.jsonl", names)
                self.assertFalse(any("notifications" in n or "login-ticket" in n or n.endswith(".sent") for n in names))
                self.assertFalse(any(n.endswith(".lock") or n.endswith(".tmp") for n in names))
                self.assertIn("config/config.local.json", names)
                self.assertIn("config/daily_tasks.json", names)
                for member in names:
                    content = zf.read(member).decode("utf-8")
                    self.assertNotIn(secret_user.lower(), content.lower(), f"Username leaked in {member}")
                self.assertIn("<user>", zf.read("logs/2026-12-05.log").decode("utf-8"))
                self.assertIn("<user>", zf.read("config/config.local.json").decode("utf-8"))
                self.assertIn("logs/launcher.log", names)
                core_log = zf.read("core/asst.log").decode("utf-8")
                self.assertIn("BlackFlow@Roguelike@Begin", core_log)
                self.assertIn("<user>", core_log)
                self.assertNotIn("old line", core_log)
                self.assertNotIn("core/asst.bak.log", names)
                self.assertIn("<user>", zf.read("logs/launcher.log").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
