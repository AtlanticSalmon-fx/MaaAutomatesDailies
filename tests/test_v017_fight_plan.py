"""Unit tests for v0.17.0 fight plans, resource safety, fallback chain, and checkpoint compatibility."""

import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import maa_config
import maa_run
import run_history


FACTORY_TASKS = {
    "StartUp": {},
    "Recruit": {"times": 4},
    "Infrast": {"mode": 0},
    "Fight": {
        "stage": "1-7",
        "series": 0,
        "stone": 0,
        "medicine": 0,
        "medicine_expire_days": 0,
    },
    "Mall": {"shopping": True},
    "Award": {"award": True},
}


class FightPlanLogicTests(unittest.TestCase):
    def test_resource_safety_iron_law_for_all_builtin_presets(self):
        dirty_tasks = {
            "StartUp": {},
            "Fight": {
                "stage": "1-7",
                "series": 0,
                "stone": 99,
                "medicine": 50,
                "expiring_medicine": 10,
                "medicine_expire_days": 7,
            },
        }
        # 2026-11-30 is Monday .. 2026-12-06 is Sunday
        week = [f"2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-05", "2026-12-06"]
        for plan in ("last", "resource", "1-7"):
            for day in week:
                for use_exp in (False, True):
                    effective, active_plan, _fallbacks, modified = maa_config.apply_fight_plan(
                        dirty_tasks, configured_plan=plan, use_expiring_medicine=use_exp, day=day
                    )
                    self.assertTrue(modified)
                    self.assertEqual(active_plan, plan)
                    fight = effective["Fight"]
                    self.assertEqual(fight["stone"], 0, f"{plan} {day} must never spend originite")
                    self.assertEqual(fight["medicine"], 0, f"{plan} {day} must never spend regular medicine")
                    self.assertEqual(fight["medicine_expire_days"], 2 if use_exp else 0)
                    self.assertNotIn("expiring_medicine", fight)

    def test_protocol_and_weekday_mapping(self):
        # "last" uses empty string "" (never "LastBattle") and falls back to ["1-7"]
        eff, plan, fallbacks, _ = maa_config.apply_fight_plan(FACTORY_TASKS, configured_plan="last", day="2026-12-01")
        self.assertEqual(plan, "last")
        self.assertEqual(eff["Fight"]["stage"], "")
        self.assertNotEqual(eff["Fight"]["stage"], "LastBattle")
        self.assertEqual(fallbacks, ["1-7"])

        # "resource" on Tue/Thu/Sat/Sun -> CE-6 with fallback ["LS-6", "1-7"]
        for day in ("2026-12-01", "2026-12-03", "2026-12-05", "2026-12-06"):
            eff, _, fallbacks, _ = maa_config.apply_fight_plan(FACTORY_TASKS, configured_plan="resource", day=day)
            self.assertEqual(eff["Fight"]["stage"], "CE-6")
            self.assertEqual(fallbacks, ["LS-6", "1-7"])

        # "resource" on Mon/Wed/Fri -> LS-6 with fallback ["1-7"]
        for day in ("2026-11-30", "2026-12-02", "2026-12-04"):
            eff, _, fallbacks, _ = maa_config.apply_fight_plan(FACTORY_TASKS, configured_plan="resource", day=day)
            self.assertEqual(eff["Fight"]["stage"], "LS-6")
            self.assertEqual(fallbacks, ["1-7"])

        # "1-7" -> fixed 1-7 with no fallback
        eff, _, fallbacks, _ = maa_config.apply_fight_plan(FACTORY_TASKS, configured_plan="1-7", day="2026-12-01")
        self.assertEqual(eff["Fight"]["stage"], "1-7")
        self.assertEqual(fallbacks, [])

    def test_legacy_custom_daily_tasks_preserved_when_plan_unset(self):
        # Unset plan + factory default -> defaults to "last"
        eff, plan, fallbacks, modified = maa_config.apply_fight_plan(FACTORY_TASKS, configured_plan=None, day="2026-12-01")
        self.assertEqual(plan, "last")
        self.assertEqual(eff["Fight"]["stage"], "")
        self.assertEqual(fallbacks, ["1-7"])
        self.assertTrue(modified)

        # Unset plan + customized stage -> auto-detected as "custom" and preserved verbatim
        for custom_override in (
            {"stage": "4-6"},
            {"stone": 1},
            {"medicine": 2},
            {"medicine_expire_days": 3},
        ):
            custom = {k: dict(v) for k, v in FACTORY_TASKS.items()}
            custom["Fight"].update(custom_override)
            eff, plan, fallbacks, modified = maa_config.apply_fight_plan(
                custom, configured_plan=None, use_expiring_medicine=True, day="2026-12-01"
            )
            self.assertEqual(plan, "custom")
            self.assertEqual(fallbacks, [])
            self.assertFalse(modified)
            self.assertEqual(eff["Fight"], custom["Fight"])

    def test_fight_skip_reason_formats_last_battle_cleanly(self):
        tasks = {"Fight": {"stage": ""}}
        self.assertEqual(
            maa_run.fight_skip_reason(tasks, ["1-7"]),
            "上次作战及 1-7 尚未解锁或还不能代理指挥，今天跳过了作战",
        )
        tasks_ce = {"Fight": {"stage": "CE-6"}}
        self.assertEqual(
            maa_run.fight_skip_reason(tasks_ce, ["LS-6", "1-7"]),
            "CE-6、LS-6 及 1-7 尚未解锁或还不能代理指挥，今天跳过了作战",
        )

    def test_run_history_launcher_status_exposes_fight_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = root / "config.local.json"
            tasks = root / "daily_tasks.json"
            tasks.write_text(json.dumps(FACTORY_TASKS), encoding="utf-8")
            cfg.write_text(json.dumps({
                "maa_dir": str(root),
                "mumu_dir": str(root),
                "instance": 0,
                "fight_plan": "resource",
                "use_expiring_medicine": True,
            }), encoding="utf-8")
            st = run_history.launcher_status(
                root, "0", run_history.datetime(2026, 12, 6, 12, 0, tzinfo=run_history.CST),
                sched={"registered": True, "enabled": True, "mode": "logon", "time": "12:30", "due": "logon", "wake_to_run": False, "status": "ok"},
                running=False, config_path=cfg, tasks_path=tasks,
            )
            self.assertEqual(st["fight_plan"], "resource")
            self.assertTrue(st["use_expiring_medicine"])


class FakeMaaCoreFallbackAndCheckpointTests(unittest.TestCase):
    def _run_with_fake_asst(self, script_behavior, *, fight_plan="last", use_expiring=False,
                            day="2026-12-01", initial_checkpoint=None, tasks=None, **extra_args):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            maa_dir = root / "maa"
            py_dir = maa_dir / "Python" / "asst"
            py_dir.mkdir(parents=True)
            adb = root / "adb.exe"
            adb.write_bytes(b"")
            tasks_path = root / "daily_tasks.json"
            tasks_path.write_text(json.dumps(tasks or FACTORY_TASKS), encoding="utf-8")
            checkpoint = root / "tasks.json"
            if initial_checkpoint is not None:
                checkpoint.write_text(json.dumps(initial_checkpoint), encoding="utf-8")
            core_log = root / "core"

            recorded_runs = []

            class FakeInstanceOptionType:
                touch_type = "touch_type"

            class FakeAsst:
                CallBackType = staticmethod(lambda fn: fn)

                def __init__(self, callback=None):
                    self.cb = callback
                    self.queue = []
                    self.next_id = 1
                    self._running = False

                @classmethod
                def load(cls, path=None, incremental_path=None, user_dir=None):
                    return True

                def set_instance_option(self, opt, val):
                    return True

                def connect(self, adb_path, serial, profile):
                    return True

                def append_task(self, name, params):
                    tid = self.next_id
                    self.next_id += 1
                    self.queue.append((tid, name, dict(params)))
                    return tid

                def start(self):
                    run_idx = len(recorded_runs)
                    batch = list(self.queue)
                    self.queue.clear()
                    recorded_runs.append([(name, params) for _, name, params in batch])
                    for tid, name, params in batch:
                        self.cb(10001, json.dumps({"taskid": tid, "taskchain": name}), None)
                        outcome = script_behavior(run_idx, name, params)
                        if outcome == "ok":
                            self.cb(10002, json.dumps({"taskid": tid, "taskchain": name}), None)
                        elif outcome == "pre_battle_10000":
                            self.cb(10000, json.dumps({"taskid": tid, "taskchain": name, "details": {}}), None)
                    self.cb(3, json.dumps({}), None)
                    return True

                def running(self):
                    return False

                def stop(self):
                    return True

            fake_asst_pkg = SimpleNamespace(asst=SimpleNamespace(Asst=FakeAsst), utils=SimpleNamespace(InstanceOptionType=FakeInstanceOptionType))
            orig_cwd = Path.cwd()
            args = SimpleNamespace(
                maa_dir=maa_dir,
                adb=adb,
                serial="127.0.0.1:16384",
                tasks=tasks_path,
                fight_plan=fight_plan,
                use_expiring_medicine=use_expiring,
                game_day=day,
                expected_profile_sha256=None,
                client_type="Official",
                touch_mode="minitouch",
                checkpoint=checkpoint,
                core_log_dir=core_log,
                check=False,
            )
            vars(args).update(extra_args)
            emitted = []
            try:
                with patch.dict(sys.modules, {"asst": fake_asst_pkg, "asst.asst": fake_asst_pkg.asst, "asst.utils": fake_asst_pkg.utils}), \
                        patch.object(maa_run, "emit", side_effect=emitted.append):
                    maa_run.run(args)
            finally:
                import os
                os.chdir(orig_cwd)
            saved = json.loads(checkpoint.read_text(encoding="utf-8")) if checkpoint.exists() else {}
            return recorded_runs, emitted, saved

    def test_last_battle_pre_battle_failure_runs_mall_award_then_falls_back_to_1_7(self):
        def behavior(run_idx, name, params):
            if run_idx == 0 and name == "Fight":
                self.assertEqual(params["stage"], "")
                return "pre_battle_10000"
            return "ok"

        runs, emitted, saved = self._run_with_fake_asst(behavior, fight_plan="last", use_expiring=True)
        # Main queue ran Mall & Award before fallback queue ran StartUp + Fight(1-7)
        self.assertEqual([n for n, _ in runs[0]], ["StartUp", "Recruit", "Infrast", "Fight", "Mall", "Award"])
        self.assertEqual([n for n, _ in runs[1]], ["StartUp", "Fight"])
        fb_fight = runs[1][1][1]
        self.assertEqual(fb_fight["stage"], "1-7")
        self.assertEqual(fb_fight["stone"], 0)
        self.assertEqual(fb_fight["medicine"], 0)
        self.assertEqual(fb_fight["medicine_expire_days"], 2)
        self.assertIn("Fight", saved["completed"])
        self.assertNotIn("skipped", saved)
        self.assertTrue(saved["queue_complete"])

    def test_last_battle_and_fallback_both_fail_marks_skipped_with_clear_label(self):
        def behavior(run_idx, name, params):
            if name == "Fight":
                return "pre_battle_10000"
            return "ok"

        runs, emitted, saved = self._run_with_fake_asst(behavior, fight_plan="last")
        self.assertEqual(len(runs), 2)
        self.assertNotIn("Fight", saved["completed"])
        self.assertEqual(
            saved["skipped"]["Fight"],
            "上次作战及 1-7 尚未解锁或还不能代理指挥，今天跳过了作战",
        )
        self.assertTrue(saved["queue_complete"])
        self.assertTrue(any("SKIPPED Fight: 上次作战及 1-7 尚未解锁" in line for line in emitted))

    def test_resource_tuesday_falls_back_ce6_then_ls6_then_1_7(self):
        seen_stages = []

        def behavior(run_idx, name, params):
            if name == "Fight":
                seen_stages.append(params["stage"])
                if params["stage"] in ("CE-6", "LS-6"):
                    return "pre_battle_10000"
            return "ok"

        runs, _emitted, saved = self._run_with_fake_asst(behavior, fight_plan="resource", day="2026-12-01")
        self.assertEqual(seen_stages, ["CE-6", "LS-6", "1-7"])
        self.assertIn("Fight", saved["completed"])
        self.assertTrue(saved["queue_complete"])

    def test_same_day_profile_change_preserves_completed_and_retries_skipped_fight(self):
        prior = {
            "identity": ["127.0.0.1:16384", "Official", "0" * 64],
            "completed": ["StartUp", "Recruit", "Infrast", "Mall", "Award"],
            "skipped": {"Fight": "上次作战及 1-7 尚未解锁或还不能代理指挥，今天跳过了作战"},
            "queue_complete": True,
        }
        runs, _emitted, saved = self._run_with_fake_asst(
            lambda _i, _n, _p: "ok", fight_plan="1-7", initial_checkpoint=prior
        )
        # Only StartUp and Fight should be queued; already completed tasks are preserved
        self.assertEqual([n for n, _ in runs[0]], ["StartUp", "Fight"])
        self.assertEqual(runs[0][1][1]["stage"], "1-7")
        self.assertIn("Fight", saved["completed"])
        self.assertIn("Recruit", saved["completed"])
        self.assertNotIn("skipped", saved)
        self.assertNotEqual(saved["identity"][2], "0" * 64)

    CUSTOM = {**FACTORY_TASKS, "Fight": {"stage": "CE-6", "medicine": 5, "stone": 3}}

    def test_resumed_fight_does_not_spend_the_chosen_items_twice(self):
        seen = []

        def fails_in_battle(_i, name, params):
            if name == "Fight":
                seen.append((params["medicine"], params["stone"]))
                return "nothing reported"
            return "ok"

        with tempfile.TemporaryDirectory() as tmp:
            kept = Path(tmp) / "tasks.json"
            with self.assertRaises(RuntimeError):
                self._run_with_fake_asst(fails_in_battle, fight_plan="custom", tasks=self.CUSTOM, checkpoint=kept)
            first = json.loads(kept.read_text(encoding="utf-8"))
        self.assertTrue(first["items_used"])
        runs, _emitted, saved = self._run_with_fake_asst(
            lambda _i, _n, _p: "ok", fight_plan="custom", tasks=self.CUSTOM, initial_checkpoint=first)
        self.assertEqual(seen, [(5, 3)])
        fight = dict(runs[0])["Fight"]
        self.assertEqual((fight["stage"], fight["medicine"], fight["stone"]), ("CE-6", 0, 0))
        self.assertIn("Fight", saved["completed"])

    def test_unreadable_checkpoint_starts_over_without_items(self):
        with tempfile.TemporaryDirectory() as tmp:
            for content in ("", "\0" * 40, "[]"):
                with self.subTest(content=content[:3]):
                    broken = Path(tmp) / "tasks.json"
                    broken.write_text(content, encoding="utf-8")
                    runs, _emitted, _saved = self._run_with_fake_asst(
                        lambda _i, _n, _p: "ok", fight_plan="custom", tasks=self.CUSTOM, checkpoint=broken)
                    self.assertEqual(len(runs[0]), len(self.CUSTOM))
                    self.assertEqual(dict(runs[0])["Fight"]["stone"], 0)
                    self.assertTrue(json.loads(broken.read_text(encoding="utf-8"))["queue_complete"])

    def test_checkpoint_different_device_still_raises(self):
        prior = {
            "identity": ["127.0.0.1:99999", "Official", "0" * 64],
            "completed": ["StartUp"],
            "queue_complete": False,
        }
        with self.assertRaisesRegex(ValueError, "Checkpoint device or profile differs"):
            self._run_with_fake_asst(lambda _i, _n, _p: "ok", fight_plan="last", initial_checkpoint=prior)


if __name__ == "__main__":
    unittest.main()
