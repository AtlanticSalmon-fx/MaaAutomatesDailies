"""Chat assistant M0: local rules, tool validation, spending confirmation, one-off fights."""

import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent import cli, faq, intents, knowledge, llm, session as session_module
from agent.session import Session
from agent.stages import StageError, find_stage, normalize_stage
from agent.tools import Action, ToolError, build_action
from daily_notifications import DailyAttempt
from maa_config import Settings
import run_daily
import run_history


def idle_status(days=None, running=False):
    info = {"running": running, "days": days or [{"status": "empty"}]}
    return lambda: (info, "状态文本")


class StageTests(unittest.TestCase):
    def test_codes_and_aliases(self):
        self.assertEqual(normalize_stage("1-7"), "1-7")
        self.assertEqual(normalize_stage("ce-6"), "CE-6")
        self.assertEqual(normalize_stage("１－７"), "1-7")
        self.assertEqual(normalize_stage("狗粮"), "LS-6")
        self.assertEqual(normalize_stage("pr-a-1"), "PR-A-1")
        self.assertEqual(normalize_stage("H5-1"), "H5-1")

    def test_rejects_unknown_stages(self):
        for bad in ("CE-9", "AP-6", "abc", "", "1-7; rm", "99-1"):
            with self.subTest(bad=bad), self.assertRaises(StageError):
                normalize_stage(bad)

    def test_finds_stage_in_sentence(self):
        self.assertEqual(find_stage("帮我刷1-7用完理智"), "1-7")
        self.assertEqual(find_stage("今天去打龙门币"), "CE-6")
        self.assertIsNone(find_stage("帮我清日常"))
        self.assertIsNone(find_stage("打10次"))


class IntentTests(unittest.TestCase):
    def parse(self, text):
        return intents.parse(text)

    def test_daily_status_stop(self):
        self.assertEqual(self.parse("帮我清日常").tool, "run_daily")
        self.assertEqual(self.parse("今天日常做完了吗").tool, "get_status")
        self.assertEqual(self.parse("还剩多少理智").tool, "get_status")
        self.assertEqual(self.parse("停").tool, "stop")
        self.assertEqual(self.parse("别刷了").tool, "stop")

    def test_fight_variants(self):
        self.assertEqual(self.parse("刷1-7用完理智").args, {"stage": "1-7"})
        self.assertEqual(self.parse("CE-6 打3次").args, {"stage": "CE-6", "times": 3})
        self.assertEqual(self.parse("刷十二次狗粮").args, {"stage": "LS-6", "times": 12})
        self.assertEqual(self.parse("吃2瓶药刷1-7").args, {"stage": "1-7", "medicine": 2})
        self.assertEqual(self.parse("碎一颗石头刷1-7").args, {"stage": "1-7", "stone": 1})
        self.assertEqual(self.parse("刷1-7，不吃药不碎石").args, {"stage": "1-7"})

    def test_asks_for_missing_amounts(self):
        self.assertIsInstance(self.parse("吃药刷1-7"), intents.Reply)
        self.assertIsInstance(self.parse("碎石刷1-7"), intents.Reply)

    def test_unmatched_goes_to_model(self):
        self.assertIsNone(self.parse("今天天气怎么样"))
        self.assertIsNone(self.parse(""))

    def test_daily_and_fight_together_asks_to_split(self):
        self.assertIsInstance(self.parse("清完日常再刷1-7"), intents.Reply)

    def test_chinese_numbers(self):
        for text, value in (("三", 3), ("十", 10), ("十二", 12), ("二十", 20), ("两", 2), ("一百零五", 105)):
            with self.subTest(text=text):
                self.assertEqual(intents.cn_number(text), value)


class ToolTests(unittest.TestCase):
    def test_fight_command(self):
        action = build_action("fight", {"stage": "1-7", "times": 3})
        self.assertFalse(action.needs_confirmation)
        self.assertEqual(action.command(), ["run_daily.py", "--fight", "1-7", "--times", "3"])

    def test_spending_needs_confirmation_before_command(self):
        action = build_action("fight", {"stage": "1-7", "stone": 1})
        self.assertTrue(action.needs_confirmation)
        with self.assertRaises(ToolError):
            action.command()
        action.confirmed = True
        self.assertEqual(action.command(), ["run_daily.py", "--fight", "1-7", "--stone", "1", "--confirm-sanity-items"])

    def test_rejects_bad_calls(self):
        for tool, args in (("shell", {}), ("fight", {"stage": "1-7", "times": 0}),
                           ("fight", {"stage": "1-7", "times": True}), ("fight", {"stage": "1-7", "stone": "3"}),
                           ("fight", {"stage": "1-7", "medicine": -1}), ("fight", {"stage": "1-7", "series": 6}),
                           ("run_daily", {"stage": "1-7"}), ("fight", {"stage": "--confirm-sanity-items"})):
            with self.subTest(tool=tool, args=args), self.assertRaises(ToolError):
                build_action(tool, args)


class SessionTests(unittest.TestCase):
    def test_daily_starts_run(self):
        out = Session(status=idle_status()).handle({"type": "user", "text": "帮我清日常"})
        self.assertEqual(out[0], {"type": "run", "args": ["run_daily.py"], "summary": "清日常"})

    def test_daily_already_done(self):
        session = Session(status=idle_status(days=[{"status": "done"}]))
        out = session.handle({"type": "user", "text": "清日常"})
        self.assertEqual([m["type"] for m in out], ["reply"])

    def test_unconfigured_does_not_start(self):
        session = Session(status=lambda: ({"error": "还没有完成设置。"}, "还没有完成设置。"))
        self.assertEqual(session.handle({"type": "user", "text": "清日常"}), [{"type": "reply", "text": "还没有完成设置。"}])

    def test_busy_refuses_new_run(self):
        out = Session(status=idle_status(running=True)).handle({"type": "user", "text": "刷1-7"})
        self.assertEqual([m["type"] for m in out], ["reply"])

    def test_confirmation_flow(self):
        session = Session(status=idle_status())
        out = session.handle({"type": "user", "text": "吃2瓶药刷1-7"})
        self.assertEqual(out[0]["type"], "confirm_request")
        self.assertIn("2 瓶理智药", out[0]["text"])
        wrong = session.handle({"type": "confirm", "id": "guess", "accept": True})
        self.assertEqual([m["type"] for m in wrong], ["reply"])
        # A wrong id also spends the pending confirmation.
        again = session.handle({"type": "confirm", "id": out[0]["id"], "accept": True})
        self.assertEqual([m["type"] for m in again], ["reply"])

    def test_confirm_accept_and_single_use(self):
        session = Session(status=idle_status())
        request = session.handle({"type": "user", "text": "碎1颗石头刷CE-6"})[0]
        ran = session.handle({"type": "confirm", "id": request["id"], "accept": True})
        self.assertEqual(ran[0]["args"][-1], "--confirm-sanity-items")
        replay = session.handle({"type": "confirm", "id": request["id"], "accept": True})
        self.assertEqual([m["type"] for m in replay], ["reply"])

    def test_new_message_drops_pending_and_reject(self):
        session = Session(status=idle_status())
        request = session.handle({"type": "user", "text": "吃1瓶药刷1-7"})[0]
        session.handle({"type": "user", "text": "状态"})
        late = session.handle({"type": "confirm", "id": request["id"], "accept": True})
        self.assertEqual([m["type"] for m in late], ["reply"])
        request = session.handle({"type": "user", "text": "吃1瓶药刷1-7"})[0]
        no = session.handle({"type": "confirm", "id": request["id"], "accept": False})
        self.assertEqual([m["type"] for m in no], ["reply"])

    def test_model_cannot_skip_confirmation(self):
        session = Session(status=idle_status(), llm=lambda text, s: ("fight", {"stage": "1-7", "stone": 5}))
        out = session.handle({"type": "user", "text": "随便帮我打点什么"})
        self.assertEqual(out[0]["type"], "confirm_request")

    def test_stop_and_status_and_garbage(self):
        session = Session(status=idle_status())
        self.assertEqual(session.handle({"type": "user", "text": "停"})[0], {"type": "stop"})
        self.assertEqual(session.handle({"type": "user", "text": "状态"})[0]["text"], "状态文本")
        self.assertEqual(session.handle(None)[0]["type"], "reply")
        self.assertIn("还没听懂", session.handle({"type": "user", "text": "讲个笑话"})[0]["text"])


class StatusTextTests(unittest.TestCase):
    def test_describe(self):
        from agent.status import describe
        text = describe({"running": False, "days": [{"status": "failed", "failure_stage": "Emulator"}],
                         "fights": [{"stage": "1-7", "times": 2, "finished_at": "2026-12-06T21:05:00+08:00",
                                     "skipped": ""}],
                         "scheduled": True, "schedule_enabled": True, "schedule_time": "08:00",
                         "fight_plan": "resource"})
        self.assertIn("启动或连接 MuMu", text)
        self.assertIn("单独刷了 1-7（2 次），21:05 完成", text)
        self.assertIn("08:00（已开启）", text)
        self.assertIn("按星期刷资源本", text)
        self.assertEqual(describe({"error": "x"}), "x")


class CliTests(unittest.TestCase):
    def test_json_lines(self):
        source = io.StringIO('{"type":"user","text":"刷1-7打2次"}\nnot json\n')
        sink = io.StringIO()
        cli.json_lines(Session(status=idle_status()), source, sink)
        lines = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual(lines[0]["args"], ["run_daily.py", "--fight", "1-7", "--times", "2"])
        self.assertEqual(lines[-1]["type"], "reply")


class FightRunnerTests(unittest.TestCase):
    def test_profile_and_gate(self):
        profile = run_daily.fight_profile("1-7", 3)
        self.assertEqual(profile["Fight"], {"stage": "1-7", "medicine": 0, "stone": 0,
                                            "medicine_expire_days": 0, "series": 1, "times": 3})
        self.assertEqual(list(profile), ["StartUp", "Fight"])
        self.assertEqual(run_daily.fight_profile("ce-6")["Fight"]["series"], 0)
        with self.assertRaises(run_daily.SanityItemsNotConfirmed):
            run_daily.fight_profile("1-7", stone=1)
        self.assertEqual(run_daily.fight_profile("1-7", stone=1, allow_sanity_items=True)["Fight"]["stone"], 1)
        for bad in ({"stage": "1-7; x"}, {"stage": "1-7", "times": 0}, {"stage": "1-7", "medicine": 100}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                run_daily.fight_profile(bad.pop("stage"), bad.pop("times", None), **bad)

    def test_run_fight_keeps_daily_history_clean(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            settings = Settings(root / "maa", root / "mumu", "0")
            attempt = DailyAttempt("2026-12-06", settings=settings)
            seen = {}

            def fake_run_module(script, args, attempt=None, *, note=None):
                seen["args"] = [str(a) for a in args]
                note("开始作战")
                checkpoint = Path(args[args.index("--checkpoint") + 1])
                checkpoint.write_text(json.dumps({"completed": ["StartUp", "Fight"], "queue_complete": True}),
                                      encoding="utf-8")

            with patch.object(run_daily, "STATE", root), \
                    patch.object(run_daily, "prepare_device", return_value=("adb", "127.0.0.1:16384", {}, False)) as prep, \
                    patch.object(run_daily, "run_module", side_effect=fake_run_module), \
                    patch.object(run_daily, "emit_progress"):
                result = run_daily.run_fight("1-7", 2, attempt=attempt)
            self.assertEqual(result["stage"], "1-7")
            self.assertIn("custom", seen["args"])
            profile = json.loads(Path(seen["args"][seen["args"].index("--tasks") + 1]).read_text(encoding="utf-8"))
            self.assertEqual(profile["Fight"]["times"], 2)
            self.assertIsNotNone(prep.call_args.kwargs["note"])
            day = root / "runs" / "mumu-0" / "2026-12-06"
            self.assertFalse((day / "history.jsonl").exists())
            self.assertFalse((day / "success.json").exists())
            self.assertEqual(run_history.day_status(root, "0", "2026-12-06")["status"], "empty")
            fights = run_history.fight_results(root, "0", "2026-12-06")
            self.assertEqual(len(fights), 1)
            self.assertEqual(fights[0]["last_event"], "作战完成：1-7 ×2")

    def test_cli_requires_fight_for_fight_options(self):
        with patch("sys.argv", ["run_daily.py", "--stone", "1"]), self.assertRaises(SystemExit):
            run_daily.main()



class PlayIntentTests(unittest.TestCase):
    LAST = {"rogue": {"theme": "Sami", "mode": 1, "runs": 20}, "reclaim": {"mode": 1, "minutes": 240}}

    def session(self, last=LAST, running=False):
        return Session(status=idle_status(running=running), last=lambda: last)

    def run_args(self, text, **kw):
        out = self.session(**kw).handle({"type": "user", "text": text})
        runs = [m for m in out if m["type"] == "run"]
        return runs[0]["args"] if runs else out[0]["text"]

    def test_award(self):
        for text in ("领一下奖励", "领奖", "收邮件"):
            with self.subTest(text=text):
                self.assertEqual(self.run_args(text), ["run_daily.py", "--award"])
        self.assertEqual(intents.parse("清日常顺便领奖励").tool, "run_daily")

    def test_rogue_said_in_full(self):
        self.assertEqual(self.run_args("打5局萨卡兹刷源石锭"),
                         ["run_daily.py", "--rogue", "Sarkaz", "--mode", "1", "--runs", "5"])
        self.assertEqual(self.run_args("集成战略凹开局三局")[-4:], ["--mode", "4", "--runs", "3"])

    def test_rogue_fills_in_the_last_choice(self):
        self.assertEqual(self.run_args("肉鸽"), ["run_daily.py", "--rogue", "Sami", "--mode", "1", "--runs", "20"])
        self.assertEqual(self.run_args("肉鸽", last={}),
                         ["run_daily.py", "--rogue", "JieGarden", "--mode", "0", "--runs", "5"])
        broken = {"rogue": {"theme": "Fire", "mode": 9, "runs": 500}}
        self.assertEqual(self.run_args("水月", last=broken),
                         ["run_daily.py", "--rogue", "Mizuki", "--mode", "0", "--runs", "5"])

    def test_rogue_bad_count(self):
        self.assertIn("1 到 99", self.run_args("水月打一百局"))

    def test_reclaim(self):
        self.assertEqual(self.run_args("刷2小时生息演算"), ["run_daily.py", "--reclaim", "1", "--minutes", "120"])
        self.assertEqual(self.run_args("生息演算进出关卡", last={}),
                         ["run_daily.py", "--reclaim", "0", "--minutes", "60"])
        self.assertIn("1、2 或 4 小时", self.run_args("刷3小时生息演算"))

    def test_busy_blocks_new_runs(self):
        self.assertIn("已经有任务在跑", self.run_args("肉鸽", running=True))

    def test_model_tool_calls_are_checked(self):
        with self.assertRaises(ToolError):
            build_action("rogue", {"theme": "Sarkaz", "squad": "突击战术分队"})
        with self.assertRaises(ToolError):
            build_action("award", {"mail": True})
        self.assertEqual(build_action("award").command(), ["run_daily.py", "--award"])

    def test_saved_choices_reader(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.local.json"
            self.assertEqual(cli.saved_choices(path), {})
            path.write_text(json.dumps(self.LAST), encoding="utf-8")
            self.assertEqual(cli.saved_choices(path)["rogue"]["theme"], "Sami")


class FollowUpTests(unittest.TestCase):
    LAST = {"rogue": {"theme": "Sami", "mode": 1, "runs": 20}, "reclaim": {"mode": 1, "minutes": 240}}

    def setUp(self):
        self.chat = Session(status=idle_status(), last=lambda: self.LAST)

    def say(self, text):
        out = self.chat.handle({"type": "user", "text": text})
        runs = [m for m in out if m["type"] == "run"]
        return runs[0]["args"] if runs else out[0]

    def test_again_repeats_the_last_task(self):
        self.assertEqual(self.say("刷1-7打3次"), ["run_daily.py", "--fight", "1-7", "--times", "3"])
        for text in ("再来一次", "再刷一次", "再来"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text), ["run_daily.py", "--fight", "1-7", "--times", "3"])

    def test_again_with_nothing_started(self):
        self.assertIn("还没开始过任务", self.say("再来一次")["text"])
        self.assertIn("说全一点", self.say("再刷5次")["text"])

    def test_more_changes_only_the_count(self):
        self.say("刷CE-6用完理智")
        self.assertEqual(self.say("再刷5次"), ["run_daily.py", "--fight", "CE-6", "--times", "5"])
        self.say("打5局萨卡兹刷源石锭")
        self.assertEqual(self.say("再打三局"), ["run_daily.py", "--rogue", "Sarkaz", "--mode", "1", "--runs", "3"])
        self.say("刷2小时生息演算")
        self.assertEqual(self.say("再刷4小时"), ["run_daily.py", "--reclaim", "1", "--minutes", "240"])

    def test_change_stage_or_theme(self):
        self.say("刷1-7打3次")
        self.assertEqual(self.say("换成CE-6"), ["run_daily.py", "--fight", "CE-6", "--times", "3"])
        self.assertEqual(self.say("改成狗粮吧"), ["run_daily.py", "--fight", "LS-6", "--times", "3"])
        self.say("打5局萨卡兹刷源石锭")
        self.assertEqual(self.say("换成水月"), ["run_daily.py", "--rogue", "Mizuki", "--mode", "1", "--runs", "5"])
        fresh = Session(status=idle_status())
        self.assertEqual(fresh.handle({"type": "user", "text": "换成CE-6"})[0]["args"], ["run_daily.py", "--fight", "CE-6"])

    def test_missing_stage_uses_the_last_or_asks(self):
        self.assertIn("刷哪一关", self.say("清理智")["text"])
        self.assertIn("刷哪一关", self.say("刷10次")["text"])
        self.say("刷1-7打3次")
        self.assertEqual(self.say("用完理智"), ["run_daily.py", "--fight", "1-7"])
        self.assertEqual(self.say("刷10次"), ["run_daily.py", "--fight", "1-7", "--times", "10"])

    def test_follow_ups_never_reuse_sanity_items(self):
        request = self.say("吃2瓶药刷1-7")
        self.assertEqual(request["type"], "confirm_request")
        self.chat.handle({"type": "confirm", "id": request["id"], "accept": True})
        self.assertEqual(self.say("再来一次"), ["run_daily.py", "--fight", "1-7"])

    def test_typed_confirmation(self):
        self.assertEqual(self.say("碎1颗石头刷CE-6")["type"], "confirm_request")
        self.assertEqual(self.say("好的")[-1], "--confirm-sanity-items")
        self.assertEqual(self.say("吃1瓶药刷1-7")["type"], "confirm_request")
        self.assertEqual(self.say("算了"), {"type": "reply", "text": "好的，不用了。"})
        # Without an open question “好” is not an order.
        self.assertIn("还没听懂", self.say("好")["text"])


class PhrasingTests(unittest.TestCase):
    def tool(self, text):
        found = intents.parse(text)
        return found.tool if isinstance(found, intents.Intent) else found

    def test_more_ways_to_say_it(self):
        for text, tool in (("做日常", "run_daily"), ("跑一下日常", "run_daily"), ("一键清", "run_daily"),
                           ("每日任务帮我做了", "run_daily"), ("停一下", "stop"), ("先停", "stop"),
                           ("中止", "stop"), ("跑完了吗", "get_status"), ("在跑吗", "get_status"),
                           ("今天干了啥", "get_status")):
            with self.subTest(text=text):
                self.assertEqual(self.tool(text), tool)

    def test_full_theme_names(self):
        for text, theme in (("打探索者的银凇止境", "Sami"), ("萨卡兹的无终奇语刷等级", "Sarkaz"),
                            ("傀影与猩红孤钻", "Phantom"), ("水月与深蓝之树", "Mizuki"),
                            ("萨卡兹肉鸽", "Sarkaz"), ("黑流树海", "BlackFlow")):
            with self.subTest(text=text):
                self.assertEqual(intents.parse(text).args["theme"], theme)

    def test_stage_nicknames(self):
        for text, stage in (("刷经验本", "LS-6"), ("打龙门币本", "CE-6"), ("钱本用完理智", "CE-6"),
                            ("刷红票本", "AP-5"), ("技能本打5次", "CA-5"), ("碳本", "SK-5")):
            with self.subTest(text=text):
                self.assertEqual(intents.parse(text).args["stage"], stage)

    def test_clear_answers_for_what_it_cannot_do(self):
        self.assertIn("都在清日常里", intents.parse("帮我收一下基建").text)
        self.assertIn("都在清日常里", intents.parse("公招").text)
        self.assertIn("不会做", intents.parse("帮我抽卡").text)
        self.assertEqual(self.tool("清日常顺便公招"), "run_daily")
        self.assertIsNone(intents.parse("今天天气怎么样"))


class DoubtTests(unittest.TestCase):
    """A sentence that refuses, postpones or asks about a task must not start it."""

    def say(self, text, llm=None):
        return Session(status=idle_status(), llm=llm).handle({"type": "user", "text": text})[0]

    def test_refused(self):
        for text in ("不要清日常", "日常里不要打肉鸽", "明天不要清日常", "今天不刷1-7"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text), {"type": "reply", "text": session_module.REFUSED})

    def test_later_question_or_unknown_words_ask_first(self):
        for text in ("明天早上八点帮我清日常", "两小时后刷1-7", "等理智满了再刷CE-6", "要不要清日常", "怎么刷1-7",
                     "日常先放着，我自己来", "1-7一次掉几个固源岩"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text)["type"], "confirm_request")
        self.assertIn("没法等到", self.say("明天清日常")["text"])

    def test_telling_or_in_a_while_asks_first(self):
        for text in ("我在刷1-7", "我在清日常", "还在刷1-7", "今天清日常了", "刷1-7了", "领奖励了", "一会再刷1-7", "一会儿清日常"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text)["type"], "confirm_request")
        for text in ("现在刷1-7", "现在清日常", "开始清日常了", "刷一会1-7", "清日常吧"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text)["type"], "run")

    def test_confirmed_doubt_starts_the_task(self):
        session = Session(status=idle_status())
        session.handle({"type": "user", "text": "明天清日常"})
        self.assertEqual(session.handle({"type": "user", "text": "好"})[0]["args"], ["run_daily.py"])

    def test_doubt_keeps_the_spending_question(self):
        out = self.say("明天吃2瓶药刷1-7")
        self.assertEqual(out["type"], "confirm_request")
        self.assertIn("2 瓶理智药", out["text"])

    def test_finished_yet_is_a_status_question(self):
        for text in ("今天日常弄完没", "日常清好了吗", "1-7打完没有？"):
            with self.subTest(text=text):
                self.assertEqual(intents.parse(text), intents.Intent("get_status"))

    def test_plain_requests_still_start(self):
        for text in ("别忘了清日常", "能帮我清日常吗", "清日常好不好", "早上好，清日常", "多刷一点龙门币", "刷1-7，别吃药",
                     "不碎石刷CE-6", "刷2小时生息演算", "打3局萨卡兹刷源石锭", "帮我刷1-7用完理智", "没钱了刷点龙门币"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text)["type"], "run")

    def test_model_answer_is_checked_too(self):
        def daily(text, session):
            return "run_daily", {}

        self.assertEqual(self.say("明天把活儿都干了", daily)["type"], "confirm_request")
        self.assertEqual(self.say("今天的活儿干一下", daily)["type"], "run")


class LlmTests(unittest.TestCase):
    def opener(self, answer=None, error=None):
        sent = []

        def open_(request, timeout):
            sent.append((json.loads(request.data.decode("utf-8")), request.full_url, timeout))
            if error is not None:
                raise error
            return io.BytesIO(json.dumps(answer, ensure_ascii=False).encode("utf-8"))

        open_.sent = sent
        return open_

    def chat(self, opener, waits=None):
        return Session(status=idle_status(), llm=llm.make_llm(opener=opener),
                       on_wait=None if waits is None else waits.append)

    def test_model_tool_call_runs_through_the_usual_checks(self):
        opener = self.opener({"tool": "fight", "args": {"stage": "CE-6", "times": 2}})
        waits = []
        out = self.chat(opener, waits).handle({"type": "user", "text": "最近缺钱，帮我弄一点"})
        self.assertEqual(out[0]["args"], ["run_daily.py", "--fight", "CE-6", "--times", "2"])
        self.assertEqual(waits, [{"type": "thinking"}])
        body, url, _ = opener.sent[0]
        self.assertEqual((body["text"], body["recent"], url), ("最近缺钱，帮我弄一点", None, llm.ENDPOINT))

    def test_model_spending_still_asks_and_bad_calls_are_refused(self):
        spend = self.chat(self.opener({"tool": "fight", "args": {"stage": "1-7", "stone": 3}}))
        self.assertEqual(spend.handle({"type": "user", "text": "随便打点"})[0]["type"], "confirm_request")
        bad = self.chat(self.opener({"tool": "fight", "args": {"stage": "--confirm-sanity-items"}}))
        self.assertEqual(bad.handle({"type": "user", "text": "随便打点"})[0]["type"], "reply")
        shell = self.chat(self.opener({"tool": "shell", "args": {}}))
        self.assertIn("没有", shell.handle({"type": "user", "text": "随便"})[0]["text"])

    def test_rules_still_answer_first_and_recent_is_sent(self):
        opener = self.opener({"reply": "好的"})
        chat = self.chat(opener)
        chat.handle({"type": "user", "text": "刷1-7打3次"})
        self.assertEqual(opener.sent, [])
        self.assertEqual(chat.handle({"type": "user", "text": "讲个笑话"})[0]["text"], "好的")
        self.assertEqual(opener.sent[0][0]["recent"], {"tool": "fight", "args": {"stage": "1-7", "times": 3}})

    def test_failures_fall_back_to_a_short_answer(self):
        import urllib.error

        limit = urllib.error.HTTPError(llm.ENDPOINT, 429, "limit", {}, None)
        down = urllib.error.HTTPError(llm.ENDPOINT, 502, "bad", {}, None)
        for error, text in ((limit, llm.LIMIT), (down, llm.UNCLEAR),
                            (urllib.error.URLError("no route"), llm.OFFLINE), (TimeoutError(), llm.OFFLINE)):
            with self.subTest(error=error):
                self.assertEqual(self.chat(self.opener(error=error)).handle({"type": "user", "text": "讲个笑话"})[0]["text"], text)
        for answer in ([], {"reply": "  "}, {"tool": 3}, {"tool": "fight", "args": "1-7"}):
            with self.subTest(answer=answer):
                self.assertEqual(self.chat(self.opener(answer)).handle({"type": "user", "text": "讲个笑话"})[0]["text"], llm.UNCLEAR)

    def test_cli_offline_flag_and_wait_message_on_stdout(self):
        out = io.StringIO()
        session = Session(status=idle_status(), llm=lambda text, s: "好的")
        cli.json_lines(session, io.StringIO('{"type":"user","text":"讲个笑话"}\n'), out)
        self.assertEqual([json.loads(line) for line in out.getvalue().splitlines()],
                         [{"type": "thinking"}, {"type": "reply", "text": "好的"}])

    def test_examples_only_the_first_time(self):
        from agent import session as session_module

        chat = self.chat(self.opener(error=TimeoutError()))
        first = chat.handle({"type": "user", "text": "讲个笑话"})[0]["text"]
        second = chat.handle({"type": "user", "text": "再讲一个笑话"})[0]["text"]
        self.assertEqual(first, llm.OFFLINE)
        self.assertEqual(second, session_module.SHORTER[llm.OFFLINE])
        self.assertNotIn("刷1-7", second)
        offline = Session(status=idle_status())
        self.assertEqual(offline.handle({"type": "user", "text": "讲个笑话"})[0]["text"], session_module.FALLBACK)
        self.assertEqual(offline.handle({"type": "user", "text": "讲个笑话"})[0]["text"], session_module.AGAIN)
        replied = self.chat(self.opener({"reply": "好的"}))
        replied.handle({"type": "user", "text": "讲个笑话"})
        self.assertEqual(replied.handle({"type": "user", "text": "讲个笑话"})[0]["text"], "好的")


class KnowledgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.guide = faq.Guide()

    def chat(self, llm=None):
        return Session(status=idle_status(), llm=llm, guide=self.guide)

    def say(self, text, **kwargs):
        return self.chat(**kwargs).handle({"type": "user", "text": text})[0]

    def test_chunks_keep_their_heading_and_size(self):
        chunks = knowledge.load()
        self.assertEqual({c.source for c in chunks}, {"MAD 说明", "MAD 报错说明", "MAA 文档"})
        self.assertIn("常见问题 › 连接错误 › 重启电脑", {c.title for c in chunks})
        self.assertFalse([c.title for c in chunks if "从源码运行" in c.title])
        long = "\n\n".join(["一二三四五六七八九十" * 10] * 9)
        self.assertEqual([len(p) for p in knowledge.split(long, 400)], [302, 302, 302])

    def test_every_written_answer_rests_on_the_documents(self):
        chunks = [knowledge.squeeze(c.text) for c in knowledge.load()]
        for entry in faq.ENTRIES:
            self.assertTrue(entry.basis, entry.ask)
            for sentence in entry.basis:
                with self.subTest(ask=entry.ask, sentence=sentence):
                    self.assertTrue(any(knowledge.squeeze(sentence) in c for c in chunks))
        self.assertEqual(len({e.ask for e in faq.ENTRIES}), len(faq.ENTRIES))

    def test_a_written_answer_comes_with_its_source(self):
        for text, part in (("maa萌新跟mumu死活连不上", "名称带 adb 的进程"), ("可以连接但是没有反应", "重启一次"),
                           ("maa下不了", "mad.kalts.it"), ("公招异常", "招聘许可"), ("日志在哪", "MAA-Daily")):
            with self.subTest(text=text):
                out = self.say(text, llm=lambda text, s: self.fail("the model was asked"))
                self.assertEqual(out["type"], "reply")
                self.assertIn(part, out["text"])
                self.assertIn("\n\n来源：MA", out["text"])

    def test_unsure_offers_a_list_and_numbers_choose(self):
        chat = self.chat()
        say = lambda text: chat.handle({"type": "user", "text": text})[0]["text"]  # noqa: E731
        listed = say("mumu怎么录屏")
        self.assertTrue(listed.startswith(session_module.CHOOSE + "1. "))
        self.assertNotIn("来源：", listed)
        self.assertEqual(len(chat.choices), 3)
        for typed, number in (("2", 2), ("第一个", 1), ("选3", 3)):
            self.assertEqual(say(typed), chat.choices[number - 1].text)
        self.assertIn("来源：", say("3"))
        chat.choices = chat.choices[:2]
        self.assertIn("只有 2 条", say("3"))
        # The list is gone after anything else, and 1-7 is a stage, not a choice.
        self.assertEqual(chat.handle({"type": "user", "text": "刷1-7"})[0]["type"], "run")
        self.assertEqual(chat.choices, [])
        self.assertEqual(say("2"), session_module.FALLBACK)

    def test_says_so_when_the_documents_have_no_answer(self):
        for text in ("怎么把窗口字体调大", "怎么更新显卡驱动"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text)["text"], session_module.UNKNOWN)

    def test_commands_never_become_questions(self):
        for text, kind in (("帮我清日常", "run"), ("能帮我清下日常吗", "run"), ("刷1-7用完理智", "run"), ("停", "stop"),
                           ("暂停", "stop"), ("停一下，卡住了", "stop"), ("不要清日常", "reply"), ("明天清日常", "confirm_request"),
                           ("每天刷1-7", "confirm_request"), ("萨卡兹肉鸽来两局", "run"), ("刷界园", "run"), ("今天日常没跑完吗", "reply"),
                           ("帮我刷肉鸽，别卡住", "confirm_request"), ("清日常，如果出错了告诉我", "confirm_request"), ("吃2瓶药刷1-7", "confirm_request")):
            with self.subTest(text=text):
                plain = Session(status=idle_status()).handle({"type": "user", "text": text})
                asked = self.chat().handle({"type": "user", "text": text})
                self.assertEqual(asked[0]["type"], kind)
                for out in plain + asked:
                    out.pop("id", None)
                self.assertEqual(plain, asked)
        self.assertEqual(self.chat(lambda text, s: ("stop", {})).handle({"type": "user", "text": "怎么又卡了，停"})[0]["type"], "stop")
        # The model still gets what is neither a rule nor a usage question.
        self.assertEqual(self.say("讲个笑话", llm=lambda text, s: "好的")["text"], "好的")
        self.assertEqual(self.say("CE-6今天开吗", llm=lambda text, s: "好的")["text"], "好的")

    def test_the_model_does_not_answer_usage_questions(self):
        text = "用这个会不会封号"
        self.assertEqual(self.say(text, llm=lambda text, s: "不会封号，放心。")["text"], session_module.UNKNOWN)
        self.assertEqual(self.say(text, llm=lambda text, s: llm.OFFLINE)["text"], llm.OFFLINE)
        self.assertEqual(self.say("能不能看看弄得怎么样了", llm=lambda text, s: ("get_status", {}))["text"], idle_status()()[1])

    def test_a_complaint_about_a_task_does_not_offer_to_start_it(self):
        for text in ("肉鸽老是选预选", "maa肉鸽问题", "刷肉鸽一直重复探索是为什么"):
            with self.subTest(text=text):
                self.assertEqual(self.say(text)["type"], "reply")

    def test_missing_documents_do_not_break_the_assistant(self):
        chat = Session(status=idle_status(), guide=faq.Guide(Path("/nonexistent/a/b")))
        self.assertIn("adb", chat.handle({"type": "user", "text": "模拟器连不上怎么办"})[0]["text"])
        self.assertEqual(chat.handle({"type": "user", "text": "清日常"})[0]["type"], "run")


class PackagingTests(unittest.TestCase):
    def test_documents_are_packaged_with_their_licence(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "windows" / "build-release.ps1").read_text(encoding="utf-8")
        self.assertIn("(Join-Path $project 'knowledge')", script)
        folder = root / "knowledge" / "maa"
        self.assertIn("AFFERO", (folder / "LICENSE").read_text(encoding="utf-8"))
        self.assertEqual({p.stem for p in folder.glob("*.md")} - {"NOTICE"}, set(knowledge.MAA_DOCS))

    def test_every_agent_module_is_packaged(self):
        root = Path(__file__).resolve().parents[1]
        script = (root / "windows" / "build-release.ps1").read_text(encoding="utf-8")
        for module in sorted((root / "agent").glob("*.py")):
            with self.subTest(module=module.name):
                self.assertIn("'" + module.name + "'", script)


if __name__ == "__main__":
    unittest.main()
