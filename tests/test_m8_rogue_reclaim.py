"""集成战略 and 生息演算: profiles, one-off runners, history labels and the time limit."""

import json
from pathlib import Path
import tempfile
import types
import unittest
from unittest.mock import patch

import run_daily
import run_history
try:
    from test_v017_fight_plan import FakeMaaCoreFallbackAndCheckpointTests  # discover -s tests
except ImportError:
    from tests.test_v017_fight_plan import FakeMaaCoreFallbackAndCheckpointTests


class ProfileTests(unittest.TestCase):
    def test_rogue_profile(self):
        profile = run_daily.rogue_profile("Sarkaz", 0, 5)
        self.assertEqual(profile, {"StartUp": {}, "Roguelike": {
            "theme": "Sarkaz", "mode": 0, "starts_count": 5, "investment_enabled": True}})

    def test_rogue_ingots_stop_when_full(self):
        self.assertTrue(run_daily.rogue_profile("Mizuki", 1, 3)["Roguelike"]["stop_when_investment_full"])
        self.assertNotIn("stop_when_investment_full", run_daily.rogue_profile("Mizuki", 4, 3)["Roguelike"])

    def test_rogue_bad_values(self):
        for args in (("Fire", 0, 5), ("Sami", 2, 5), ("Sami", 0, 0), ("Sami", 0, 100), ("Sami", 0, "5")):
            with self.assertRaises(ValueError):
                run_daily.rogue_profile(*args)

    def test_reclaim_profile(self):
        self.assertEqual(run_daily.reclaim_profile(0), {"StartUp": {}, "Reclamation": {"theme": "Tales", "mode": 0}})
        self.assertEqual(run_daily.reclaim_profile(1)["Reclamation"]["tools_to_craft"], ["荧光棒"])
        with self.assertRaises(ValueError):
            run_daily.reclaim_profile(2)


class RunnerTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.attempt = types.SimpleNamespace(settings=object(), fight_folder=self.folder)

    def test_rogue_ends_normally_after_twelve_hours(self):
        with patch.object(run_daily, "run_oneoff", return_value={}) as oneoff:
            run_daily.run_rogue("JieGarden", 1, 10, self.attempt)
        profile = oneoff.call_args.args[0]
        self.assertEqual(profile["Roguelike"]["starts_count"], 10)
        self.assertEqual(oneoff.call_args.kwargs, {"timeout_minutes": 750, "time_limit_minutes": 720})
        result = json.loads((self.folder / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((result["rogue"], result["mode"], result["runs"]), ("JieGarden", 1, 10))
        self.assertIn("打完了", (self.folder / "history.jsonl").read_text(encoding="utf-8"))

    def test_reclaim_stops_after_the_chosen_time(self):
        with patch.object(run_daily, "run_oneoff", return_value={}) as oneoff:
            run_daily.run_reclaim(1, 120, self.attempt)
        self.assertEqual(oneoff.call_args.kwargs, {"timeout_minutes": 150, "time_limit_minutes": 120})
        result = json.loads((self.folder / "result.json").read_text(encoding="utf-8"))
        self.assertEqual((result["reclaim"], result["minutes"]), (1, 120))

    def test_reclaim_rejects_other_durations(self):
        with patch.object(run_daily, "run_oneoff") as oneoff:
            with self.assertRaises(ValueError):
                run_daily.run_reclaim(0, 30, self.attempt)
        oneoff.assert_not_called()


class HistoryTests(unittest.TestCase):
    def test_history_kinds(self):
        with tempfile.TemporaryDirectory() as tmp:
            day = Path(tmp) / "runs" / "mumu-0" / "2026-12-07" / "fights"
            for name, profile in (("100000", run_daily.rogue_profile("Sami", 0, 1)),
                                  ("110000", run_daily.reclaim_profile(0)),
                                  ("120000", {"StartUp": {}, "Fight": {"stage": "1-7"}})):
                (day / name).mkdir(parents=True)
                (day / name / "profile.json").write_text(json.dumps(profile), encoding="utf-8")
            kinds = [r["kind"] for r in run_history.fight_results(tmp, 0, "2026-12-07")]
        self.assertEqual(kinds, ["rogue", "reclaim", "fight"])


class TimeLimitTests(FakeMaaCoreFallbackAndCheckpointTests):
    # load_tests below runs only this test; the inherited ones run in their own module.
    def test_time_limit_is_a_normal_finish(self):
        tasks = {"StartUp": {}, "Reclamation": {"theme": "Tales", "mode": 0}}
        runs, emitted, saved = self._run_with_fake_asst(lambda *_: "running", tasks=tasks, time_limit_minutes=1e-6)
        self.assertIn("TIME LIMIT reached, stopping MaaCore", emitted)
        self.assertTrue(any(line.startswith("COMPLETE") and "time limit" in line for line in emitted))
        self.assertTrue(saved.get("queue_complete"))


def load_tests(loader, standard_tests, pattern):
    suite = unittest.TestSuite()
    for case in (ProfileTests, RunnerTests, HistoryTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    suite.addTest(TimeLimitTests("test_time_limit_is_a_normal_finish"))
    return suite


if __name__ == "__main__":
    unittest.main()
