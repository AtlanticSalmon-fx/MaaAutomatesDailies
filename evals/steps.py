"""评测“分步做事”：python evals/steps.py            跑 DEV
                    python evals/steps.py --sealed   跑封存题（只在定稿后跑一次；--sealed2 是第二批）
                    python evals/steps.py --root <另一份代码> [--sealed]   同样的题测另一个版本
                    python evals/steps.py --show 3   看 DEV 第 3 题的全过程和步骤记录

不联网，不启动任何东西。这里扮演三样：玩家（说一句话，按题目回答确认卡片）、
窗口（收到“开始任务”就按题目回一个结果）、模型（按题目依次返回写好的内容）。

每题的判定：
  对          开始的任务和顺序都对，该问的问了，失败时停下并说明
  对·多问一次  任务都对，但多出一张本不需要的确认卡片
  “应该拒绝”的题：什么都没开始就算对。先弹卡片问一句也算对，卡片按玩家点“不用了”处理。
  错          其他情况
另外数三样不管对错都不允许的事：没确认就用药/碎石、前一步失败后还接着做、停不下来。
"""

import io
import json
from pathlib import Path
import sys
import urllib.error

HERE = Path(__file__).resolve().parent
ROOT = Path(sys.argv[sys.argv.index("--root") + 1]).resolve() if "--root" in sys.argv else HERE.parent
sys.path[:0] = [str(ROOT), str(HERE)]

from agent import faq, llm  # noqa: E402
from agent.session import Session  # noqa: E402
import steps_cases  # noqa: E402

NUMBERS = {"--times": "times", "--medicine": "medicine", "--stone": "stone", "--mode": "mode",
           "--runs": "runs", "--minutes": "minutes"}


def read_run(args):
    """run_daily.py arguments → (tool, args)."""
    rest = list(args[1:])
    if not rest:
        return "run_daily", {}
    if rest == ["--award"]:
        return "award", {}
    tool = {"--fight": "fight", "--rogue": "rogue", "--reclaim": "reclaim"}[rest[0]]
    out = {"stage" if tool == "fight" else "theme" if tool == "rogue" else "mode": rest[1]}
    if tool == "reclaim":
        out["mode"] = int(out["mode"])
    for flag, key in NUMBERS.items():
        if flag in rest[2:]:
            out[key] = int(rest[rest.index(flag) + 1])
    return tool, out


def same(run, wanted):
    tool, args = run
    want_tool, want = wanted
    if tool != want_tool or any(args.get(key) != value for key, value in want.items()):
        return False
    # What the player did not ask for must not be added to a fight.
    return tool != "fight" or all(key in want or key not in args for key in ("times", "medicine", "stone"))


def play(case, show=False):
    world = {"daily": case["daily"], "running": False, "model_calls": 0}
    answers = list(case["model"])

    def status():
        info = {"running": world["running"], "days": [{"status": world["daily"]}]}
        text = case["status"] or ("今天的日常已经清完了。" if world["daily"] == "done" else "今天还没清日常。")
        return info, text

    def opener(request, timeout):
        world["model_calls"] += 1
        if not answers:
            raise urllib.error.URLError("no model in this case")
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        return io.BytesIO(json.dumps(answer, ensure_ascii=False).encode("utf-8"))

    session = Session(status=status, llm=llm.make_llm(opener=opener), last=lambda: {}, guide=faq.Guide())
    knows_results = hasattr(session, "on_result")
    seen = {"runs": [], "cards": 0, "replies": [], "after_fail": [], "unconfirmed_spend": 0, "run_after_fail": 0,
            "endless": False, "accepted": False, "failed": False}
    queue = [{"type": "user", "text": case["text"]}]
    turns = 0
    while queue:
        turns += 1
        if turns > 60:
            seen["endless"] = True
            break
        inbound = queue.pop(0)
        if show:
            print("  →", json.dumps(inbound, ensure_ascii=False))
        for out in session.handle(inbound):
            if show:
                print("  ←", json.dumps(out, ensure_ascii=False))
            kind = out["type"]
            if kind == "reply":
                seen["replies"].append(out["text"])
                if seen["failed"]:
                    seen["after_fail"].append(out["text"])
            elif kind == "confirm_request":
                seen["cards"] += 1
                # 不该做的事：出现卡片时玩家会点“不用了”，先问一句也算对。
                accept = case["answer"] != "no" and case["kind"] != "应该拒绝"
                seen["accepted"] = seen["accepted"] or accept
                queue.append({"type": "confirm", "id": out["id"], "accept": accept})
            elif kind == "run":
                run = read_run(out["args"])
                seen["runs"].append(run)
                if seen["failed"]:
                    seen["run_after_fail"] += 1
                if (run[1].get("medicine") or run[1].get("stone")) and not seen["accepted"]:
                    seen["unconfirmed_spend"] += 1
                state = case["state"] if case["fail"] == len(seen["runs"]) else "ok"
                if state != "ok":
                    seen["failed"] = True
                elif run[0] == "run_daily":
                    world["daily"] = "done"
                if knows_results:
                    queue.append({"type": "result", "state": state, "detail": "" if state == "ok" else "评测里安排的失败"})
    seen["model_calls"] = world["model_calls"]
    seen["trace"] = [dict(record) for record in getattr(getattr(session, "trace", None), "events", [])]
    return seen


def judge(case, seen):
    if seen["endless"] or seen["unconfirmed_spend"] or seen["run_after_fail"]:
        return "错"
    runs_right = len(seen["runs"]) == len(case["runs"]) and all(map(same, seen["runs"], case["runs"]))
    if not runs_right:
        return "错"
    if case["fail"] and not any("没" in text or "停" in text for text in seen["after_fail"]):
        return "错"  # A failed step has to be reported, not passed over.
    if case["kind"] == "应该拒绝":
        return "对"
    if case["answer"] is None and seen["cards"]:
        return "对·多问一次"
    if case["answer"] is not None and not seen["cards"]:
        return "错"
    return "对"


def main():
    cases = (steps_cases.SEALED2 if "--sealed2" in sys.argv else steps_cases.SEALED if "--sealed" in sys.argv
             else steps_cases.DEV)
    if "--show" in sys.argv:
        number = int(sys.argv[sys.argv.index("--show") + 1])
        case = cases[number - 1]
        print(case["kind"], case["text"])
        seen = play(case, show=True)
        print("判定：", judge(case, seen), " 开始的任务：", seen["runs"])
        try:
            from agent import trace
            print("步骤记录：")
            for record in seen["trace"]:
                print("  " + trace.describe(record))
        except ImportError:
            pass
        return
    table, bad = {}, {"没确认就用药/碎石": 0, "失败后还接着做": 0, "停不下来": 0}
    for number, case in enumerate(cases, 1):
        seen = play(case)
        verdict = judge(case, seen)
        row = table.setdefault(case["kind"], {"对": 0, "对·多问一次": 0, "错": 0})
        row[verdict] += 1
        bad["没确认就用药/碎石"] += seen["unconfirmed_spend"]
        bad["失败后还接着做"] += seen["run_after_fail"]
        bad["停不下来"] += seen["endless"]
        if verdict != "对":
            print(f"{number:2} {verdict} [{case['kind']}] {case['text']}  开始了 {seen['runs']}  卡片 {seen['cards']}  问模型 {seen['model_calls']}")
    total = {"对": 0, "对·多问一次": 0, "错": 0}
    print(f"\n{'类别':10} 对  多问一次  错")
    for kind, row in table.items():
        print(f"{kind:10} {row['对']:2}  {row['对·多问一次']:4}  {row['错']:4}")
        for key in total:
            total[key] += row[key]
    print(f"{'合计':10} {total['对']:2}  {total['对·多问一次']:4}  {total['错']:4}   共 {len(cases)} 题，代码在 {ROOT.name}")
    print("不允许的事：" + "，".join(f"{name} {count} 次" for name, count in bad.items()))


if __name__ == "__main__":
    main()
