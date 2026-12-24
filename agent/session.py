"""One chat conversation: rules first, then (from M2 on) the language model.

A request that names several tasks is done in steps, see agent.plan.
"""

import re
import time

from agent import guard, intents, plan as plans
from agent import llm as llm_texts
from agent.tools import ToolError, build_action
from agent.trace import Trace


FALLBACK = "这句我还没听懂。可以这样说：“帮我清日常”“刷1-7用完理智”“打5局萨卡兹”。说“帮助”看我会做的全部事情。"
# After the examples were shown once, later misses get a short answer.
AGAIN = "还是没听懂，换个说法试试，或者说“帮助”。"
SHORTER = {
    FALLBACK: AGAIN,
    llm_texts.UNCLEAR: AGAIN,
    llm_texts.OFFLINE: "没听懂，也还是连不上 mad.kalts.it。换个说法试试，或者说“帮助”。",
    llm_texts.LIMIT: "今天交给模型的次数用完了，换个常用说法试试。",
}
REFUSED = "好，这次先不动。要停下正在跑的任务，说“停”。"
UNKNOWN = ("这个我在说明里没查到，不乱猜。可以换个说法再问，"
           "或者到 https://mad.kalts.it/#feedback 反馈，附上「导出诊断包」生成的文件。")
CHOOSE = "我没把握，不乱猜。下面哪个是你想问的？回个数字，我把写好的说明给你看：\n"
SEVERAL = "你问的可能是下面某一个，回个数字：\n"
NONE_OF_THEM = "都不是的话，换个说法再问。"
PICK = re.compile(r"^(?:选|第)?\s*([1-3一二三])\s*(?:个|条)?[!！。.吧]*$")
SEVERAL_STAGES = "一句话里有几个关卡，我不确定每关刷几次。可以说“CE-6和LS-6各刷3次”，或者“先刷CE-6 3次，再刷LS-6 2次”。"
IF_NOT_DONE = re.compile(r"没.{0,4}?(?:就|的话)|如果|要是|(?:完|好|过)了?的话")
BUSY = "正在按步骤做事，等它做完，或者说“停”。只想取消后面的，说“后面的不做了”。"
CANCEL_REST = re.compile(r"(?:后面|剩下|其他|别的|接下来)的?(?:步骤|任务|事)?(?:都|也|就)?(?:不用|不要|别|不|取消)(?:再)?(?:做|弄|刷|打|继续|管)?了?"
                         r"|不用继续|别继续了?|取消后面")
THINKING = {"type": "thinking"}  # Sent before the (slow) model is asked; the window shows 正在想….
# Typed answers while a 确定 / 不用了 question is open.
YES = re.compile(r"^(?:好|好的|好啊|行|可以|确定|确认|嗯|对|是|没问题|ok|yes|y)[!！。.~啊吧的呀]*$", re.I)
NO = re.compile(r"^(?:算了|不用了?|不要了?|取消|不了|别了|no|n)[!！。.~啊吧的呀]*$", re.I)


class Session:
    """handle() takes one inbound message and returns the outbound messages.

    Inbound:  {"type": "user", "text": ...}
              {"type": "confirm", "id": ..., "accept": true|false}
              {"type": "result", "state": "ok"|"fail"|"stop"|"skip", "detail": ...}
                  how the run started by the last "run" message ended
    Outbound: {"type": "reply", "text": ...}
              {"type": "confirm_request", "id": ..., "text": ...}
              {"type": "run", "args": [...], "summary": ...}   the window starts it
              {"type": "stop"}                                 the window stops its job
              {"type": "thinking"}  via on_wait, before the model is asked
    """

    def __init__(self, status=None, llm=None, last=None, on_wait=None, guide=None, trace=None, clock=time.monotonic):
        # status() returns (info, text); llm(text, session) returns (tool, args) or a reply str;
        # last() returns the launcher's saved 集成战略 / 生息演算 choices.
        self.status = status
        self.llm = llm
        self.last = last
        self.guide = guide  # Answers usage questions on this computer, see agent.faq.Guide.
        self.choices = []  # What the numbers of the last list stand for.
        self.pending = None
        self.recent = None  # The Intent last started here, for follow-ups such as “再来一次”.
        self.on_wait = on_wait  # Called with THINKING before the (slow) model is asked.
        self.examples_shown = False
        self.plan = None  # The request being done in steps, see agent.plan.
        self.trace = trace if trace is not None else Trace()
        self.clock = clock
        self.plans_made = 0

    def handle(self, message):
        kind = message.get("type") if isinstance(message, dict) else None
        if kind == "user":
            return self.on_user(str(message.get("text") or ""))
        if kind == "confirm":
            return self.on_confirm(message.get("id"), message.get("accept") is True)
        if kind == "result":
            return self.on_result(message)
        return [reply("收到了无法识别的消息。")]

    def on_user(self, text):
        if self.pending is not None:
            answer = text.strip()
            if YES.match(answer):
                return self.on_confirm(self.pending.id, True)
            if NO.match(answer):
                return self.on_confirm(self.pending.id, False)
        # Any other new request cancels an unanswered confirmation.
        if self.pending is not None and isinstance(self.pending.action, plans.Plan):
            self.close(self.pending.action, "declined", reason="new_message")
        self.pending = None
        if self.running_plan() is not None and CANCEL_REST.search(text):
            self.plan.drop_rest()
            self.trace.add("stop", plan=self.plan.trace_id, reason="player_cancelled_rest")
            return [reply("好，现在这一步做完就停，后面的不再开始。")]
        pick = PICK.match(text.strip())
        if pick and self.choices:
            # The list stays, so that the next number still works.
            number = "123".find(pick[1]) + 1 or "一二三".index(pick[1]) + 1
            if number > len(self.choices):
                return [reply(f"上面只有 {len(self.choices)} 条，回 1 到 {len(self.choices)} 的数字。")]
            return [reply(self.choices[number - 1].text)]
        self.choices = []
        found = intents.parse(text, self.recent)
        if self.guide is not None:
            answer = self.explain(text, found)
            if answer is not None:
                return [reply(answer)]
        planned = plans.split(text, self.recent)
        if planned is not None:
            return self.begin_split(text, *planned)
        # The rules caught one task in a sentence that asks for more. Doing just that one would
        # quietly drop the rest, so the model gets the sentence; without it the rules' reading
        # (understood) stands, but it asks first.
        understood, partly = None, False
        if isinstance(found, intents.Intent) and intents.doubt(text) not in ("refused", "question"):
            if found.tool == "fight" and len(plans.stages_in(text)) > 1:
                if self.llm is None:
                    return [reply(SEVERAL_STAGES)]
                found = None
            elif found.tool in intents.STARTING_TOOLS and plans.joined(text) and intents.doubt(text) != "later":
                understood, partly = found, True
            elif found.tool == "get_status" and IF_NOT_DONE.search(text):
                understood = found  # “看看清了没，没清就清掉” wants more than the status.
            if understood is not None and self.llm is not None:
                found = None
        if isinstance(found, intents.Reply):
            return [reply(found.text)]
        if found is None:
            if self.llm is None:
                return [reply(self.missed(FALLBACK))]
            if self.on_wait is not None:
                self.on_wait(dict(THINKING))
            answer = self.llm(text, self)
            if understood is not None and isinstance(answer, str) and answer in SHORTER:
                answer = (understood.tool, understood.args)  # The model cannot be asked: as the rules read it.
            elif understood is not None:
                partly = False
            if isinstance(answer, str):
                # The model may turn a sentence into a command, but not answer a usage question:
                # it has not read the documents.
                if (self.guide is not None and answer not in SHORTER
                        and intents.usage_question(text, found) is not None):
                    items, _ = self.guide.nearest(text)
                    answer = self.offer(CHOOSE, items) if items else UNKNOWN
                return [reply(self.missed(answer))]
            if isinstance(answer, list) and not (len(answer) == 1 and answer[0][0] != "get_status"):
                return self.begin_model(text, answer)
            tool, args = answer[0] if isinstance(answer, list) else answer  # One task: as before.
        else:
            tool, args = found.tool, found.args
        try:
            action = build_action(tool, args, self.last() if self.last is not None else None)
        except ToolError as exc:
            return [reply(str(exc))]
        reason = intents.doubt(text, understood=found is None) if tool in intents.STARTING_TOOLS else None
        if reason == "refused":
            return [reply(REFUSED)]
        return self.perform(action, "partly" if partly else reason)

    def explain(self, text, found):
        """The answer to a usage question, or None when this is not one."""
        if intents.may_ask(text, found):
            answers = self.guide.answers(text)
            if len(answers) == 1:
                return answers[0].text
            if answers:
                return self.offer(SEVERAL, answers)
        asked = intents.usage_question(text, found)
        if asked is None:
            return None
        # Nothing written for it: never guess, let the player choose.
        items, clear = self.guide.nearest(text)
        if asked == "maybe" and not clear:
            return None
        return self.offer(CHOOSE, items) if items else UNKNOWN

    def offer(self, lead, items):
        self.choices = items
        return lead + "".join(f"{n}. {item.title}\n" for n, item in enumerate(items, 1)) + NONE_OF_THEM

    def missed(self, text):
        """Examples the first time; a short answer for later misses."""
        if text not in SHORTER:
            return text
        if self.examples_shown:
            return SHORTER[text]
        self.examples_shown = True
        return text

    def perform(self, action, doubt=None):
        if action.tool == "get_status":
            if self.status is None:
                return [reply("暂时查不到状态。")]
            text = self.status()[1]
            running = self.running_plan()
            if running is not None:
                text += f"\n正在按步骤做：第 {running.steps.index(running.current()) + 1} 步，共 {len(running.steps)} 步。"
            return [reply(text)]
        if action.tool == "stop":
            return [{"type": "stop"}]  # The window says whether there was something to stop.
        if self.running_plan() is not None:
            return [reply(BUSY)]  # Its result would be taken for the result of the plan's step.
        info = self.status()[0] if self.status is not None else {}
        if info.get("error"):
            return [reply(info["error"])]
        if info.get("running"):
            return [reply("已经有任务在跑了。等它结束，或者说“停”。")]
        if action.tool == "run_daily":
            today = (info.get("days") or [{}])[-1]
            if today.get("status") in ("done", "done_partial"):
                return [reply("今天的日常已经清完了。想多刷图可以说“刷1-7用完理智”。")]
        if action.needs_confirmation or doubt:
            self.pending = guard.new_confirmation(action)
            args = action.args
            text = "现在开始" + action.summary + "吗？"
            if action.needs_confirmation:
                text = guard.confirmation_text(args["stage"], args["times"], args["medicine"], args["stone"])
            if doubt == "later":
                text = "我没法等到你说的时候再开始。" + text
            if doubt == "partly":
                text = "这句话我只听懂了一部分。" + text
            return [{"type": "confirm_request", "id": self.pending.id, "text": text}]
        return self.start(action)

    def on_confirm(self, confirmation_id, accept):
        pending, self.pending = self.pending, None
        if pending is None or not isinstance(confirmation_id, str) or confirmation_id != pending.id:
            return [reply("这个确认已经过期了，请重新说一次要做什么。")]
        if isinstance(pending.action, plans.Plan):
            return self.on_plan_answer(pending.action, accept)
        if not accept:
            return [reply("好的，不用了。")]
        pending.action.confirmed = True
        return self.start(pending.action)

    # --- A request done in steps (agent.plan) ---

    def running_plan(self):
        return self.plan if self.plan is not None and not self.plan.closed and self.plan.waiting() else None

    def begin_split(self, text, found, doubts):
        """The local rules read the sentence as several tasks."""
        kept = [intent for intent, doubt in zip(found, doubts) if doubt != "refused"]
        if not kept:
            return [reply(REFUSED)]
        reason = "partly_refused" if len(kept) < len(found) else next((d for d in ("later", "unsure") if d in doubts), None)
        return self.begin([(intent.tool, intent.args) for intent in kept], "rules", text, reason)

    def begin_model(self, text, calls):
        """The model answered with a list of steps."""
        reason = None
        if any(tool in intents.STARTING_TOOLS for tool, _ in calls):
            reason = intents.doubt(text, understood=True)
        if reason == "refused":
            return [reply(REFUSED)]
        return self.begin(calls, "model", text, reason)

    def begin(self, calls, source, text, reason):
        if self.running_plan() is not None:
            return [reply(BUSY)]
        self.plans_made += 1
        name = f"P{self.plans_made}"
        try:
            actions = self.build(calls)
        except ToolError as exc:
            # One bad step and nothing starts: half a plan is not what was asked for.
            self.trace.add("refuse", plan=name, source=source, reason="bad_step")
            return [reply(str(exc))]
        problem = plans.over_limits(actions)
        if problem:
            self.trace.add("refuse", plan=name, source=source, reason="over_limits")
            return [reply(problem)]
        plan = plans.Plan([plans.Step(action) for action in actions], source=source, text=text[:200],
                          started_at=self.clock(), model_calls=1 if source == "model" else 0, trace_id=name)
        self.trace.add("plan", plan=name, source=source, steps=[trace_call(action) for action in actions])
        tasks = [step for step in plan.steps if step.tool in intents.STARTING_TOOLS]
        if tasks and (reason or any(step.action.needs_confirmation for step in tasks)):
            return self.ask_plan(plan, reason)
        out = []
        if len(tasks) > 1:
            out.append(reply(f"分 {len(tasks)} 步做，前一步没做完，后面的不会开始：" + plans.numbered(tasks)))
        self.plan = plan
        return out + self.advance(plan)

    def build(self, calls):
        last = self.last() if self.last is not None else None
        return [build_action(tool, args, last) for tool, args in calls]

    def ask_plan(self, plan, reason):
        """One 确定 / 不用了 question for everything in the plan that has not started."""
        tasks = [step for step in plan.steps if step.state == plans.TODO and step.tool in intents.STARTING_TOOLS]
        lead = {"later": "我没法等到你说的时候再开始。", "partly_refused": "你说不要的我去掉了。"}.get(reason, "")
        if reason == "informed":
            # What the look-up said is shown as it is; it decides nothing by itself.
            looked = next((s.detail for s in reversed(plan.steps) if s.tool == "get_status" and s.detail), "")
            lead = "查过了：" + looked.split("\n")[0][:60] + "\n" if looked else "查过了。"
        if len(tasks) == 1:
            text = lead + "接下来要" + tasks[0].action.summary + "。"
        else:
            text = lead + f"接下来分 {len(tasks)} 步做：" + plans.numbered(tasks) + "\n"
        spending = False
        for step in tasks:
            if step.action.needs_confirmation:
                args = step.action.args
                text += guard.spending_text(args["stage"], args["times"], args["medicine"], args["stone"])
                spending = True
        text += "确定吗？" if spending else "现在开始吗？"
        self.plan = plan
        self.pending = guard.new_confirmation(plan)
        self.trace.add("ask", plan=plan.trace_id, reason=reason or "spending")
        return [{"type": "confirm_request", "id": self.pending.id, "text": text}]

    def on_plan_answer(self, plan, accept):
        if plan.closed or plan is not self.plan:
            return [reply("这个确认已经过期了，请重新说一次要做什么。")]
        if not accept:
            plan.drop_rest()
            text = plans.report(plan) if any(s.state != plans.DROPPED and s.tool != "get_status" for s in plan.steps) else ""
            self.close(plan, "declined")
            return [reply("好的，不用了。" + ("\n" + text if text else ""))]
        self.trace.add("approved", plan=plan.trace_id)
        for step in plan.steps:
            if step.state == plans.TODO:
                step.informed = False
                step.action.confirmed = True
        return self.advance(plan)

    def advance(self, plan):
        """Run steps until one has to wait for the window or the player, or the plan ends."""
        out, extra = [], ""
        while True:
            step = plan.current()
            if step is None:
                # Only a step that looked something up hands the decision back to the model.
                if plan.source == "model" and plan.steps[-1].tool == "get_status" and plan.steps[-1].state == plans.DONE:
                    extra, added = self.consult(plan)
                    if added:
                        continue
                break
            number = plan.steps.index(step) + 1
            if step.tool == "get_status":
                step.state, step.detail = plans.DONE, (self.status()[1] if self.status is not None else "暂时查不到状态。")
                self.trace.add("look", plan=plan.trace_id, step=number, tool=step.tool)
                continue
            if step.tool == "stop":
                out.append({"type": "stop"})
                step.state = plans.DONE
                self.trace.add("start", plan=plan.trace_id, step=number, tool=step.tool)
                continue
            if step.informed:
                # Proposed after the model read a tool result: the player decides, not that text.
                return out + self.ask_plan(plan, "informed")
            stopped = self.may_not_start(plan, step)
            if stopped:
                step.state, step.detail = plans.NOT_STARTED, stopped
                self.trace.add("stop", plan=plan.trace_id, step=number, tool=step.tool, reason=step.reason)
                plan.drop_rest()
                break
            info = self.status()[0] if self.status is not None else {}
            if step.tool == "run_daily" and (info.get("days") or [{}])[-1].get("status") in ("done", "done_partial"):
                step.state = plans.ALREADY
                self.trace.add("skip", plan=plan.trace_id, step=number, tool=step.tool, reason="already_done_today")
                continue
            step.state = plans.RUNNING
            self.trace.add("start", plan=plan.trace_id, step=number, tool=step.tool, args=plans.clean_args(step.action.args))
            return out + self.start(step.action)
        text = plans.report(plan, extra)
        self.close(plan, "end")
        return out + ([reply(text)] if text else [])

    def may_not_start(self, plan, step):
        """Why this step cannot start now, or None. Sets step.reason for the record."""
        step.reason = None
        info = self.status()[0] if self.status is not None else {}
        if self.clock() - plan.started_at > plans.MAX_SECONDS:
            step.reason = "too_long"
            return f"从开始到现在超过 {plans.MAX_SECONDS // 3600} 小时了"
        if info.get("error"):
            step.reason = "not_set_up"
            return info["error"]
        # Only before the first task: later the window itself refuses (and reports) a start it cannot make.
        if info.get("running") and not any(s.state == plans.DONE and s.tool in intents.STARTING_TOOLS for s in plan.steps):
            step.reason = "busy"
            return "已经有任务在跑了。等它结束，或者说“停”"
        return None

    def consult(self, plan):
        """Show the model how the steps ended. Returns (text for the report, were steps added)."""
        seen = plan.steps[-1].detail
        if plan.model_calls >= plans.MAX_MODEL_CALLS or self.llm is None:
            self.trace.add("stop", plan=plan.trace_id, reason="model_call_limit")
            return seen, False
        plan.model_calls += 1
        if self.on_wait is not None:
            self.on_wait(dict(THINKING))
        began = self.clock()
        answer = self.llm(plan.text, self, plan.history())
        self.trace.add("model", plan=plan.trace_id, calls=plan.model_calls, seconds=round(self.clock() - began, 1))
        if isinstance(answer, str):
            # The model's words come after what the status really says, never instead of it.
            return (seen if answer in SHORTER else seen + "\n" + answer), False
        calls = answer if isinstance(answer, list) else [answer]
        if all(tool == "get_status" for tool, _ in calls):
            self.trace.add("stop", plan=plan.trace_id, reason="model_looked_again")
            return seen, False
        try:
            actions = self.build(calls)
        except ToolError as exc:
            self.trace.add("refuse", plan=plan.trace_id, reason="bad_step")
            return seen + "\n" + str(exc), False
        problem = plans.over_limits(actions, [s.action for s in plan.steps])
        if problem:
            self.trace.add("refuse", plan=plan.trace_id, reason="over_limits")
            return seen + "\n" + problem, False
        plan.steps += [plans.Step(action, informed=True) for action in actions]
        self.trace.add("plan", plan=plan.trace_id, source="model", steps=[trace_call(action) for action in actions])
        return seen, True

    def on_result(self, message):
        """The window says how the run of the current step ended."""
        plan = self.running_plan()
        if plan is None:
            return []  # A single task: the window shows its own card.
        step = plan.current()
        step.state = plans.FROM_WINDOW.get(message.get("state"), plans.FAILED)
        step.detail = " ".join(str(message.get("detail") or "").split())[:200]
        self.trace.add("result", plan=plan.trace_id, step=plan.steps.index(step) + 1, tool=step.tool, state=step.state)
        if step.state != plans.DONE:
            plan.drop_rest()
        return self.advance(plan)

    def close(self, plan, event, reason=None):
        if plan.closed:
            return
        plan.closed = True
        plan.drop_rest()
        self.trace.add(event, plan=plan.trace_id, reason=reason, state="/".join(step.state for step in plan.steps))
        if self.plan is plan:
            self.plan = None

    def start(self, action):
        # Follow-ups reuse the stage and count, never the 理智药 / 源石 amounts.
        args = dict(action.args)
        if action.tool == "fight":
            args = {k: v for k, v in args.items() if k in ("stage", "times") and v is not None}
        self.recent = intents.Intent(action.tool, args)
        return start(action)


def trace_call(action):
    args = plans.clean_args(action.args)
    return action.tool + ("(" + ", ".join(f"{k}={v}" for k, v in args.items()) + ")" if args else "")


def reply(text):
    return {"type": "reply", "text": text}


def start(action):
    # No 好的，开始… reply: the window shows the run as a card in the chat.
    return [{"type": "run", "args": action.command(), "summary": action.summary}]
