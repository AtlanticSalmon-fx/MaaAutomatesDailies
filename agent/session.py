"""One chat conversation: rules first, then (from M2 on) the language model."""

import re

from agent import guard, intents
from agent import llm as llm_texts
from agent.tools import ToolError, build_action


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
THINKING = {"type": "thinking"}  # Sent before the (slow) model is asked; the window shows 正在想….
# Typed answers while a 确定 / 不用了 question is open.
YES = re.compile(r"^(?:好|好的|好啊|行|可以|确定|确认|嗯|对|是|没问题|ok|yes|y)[!！。.~啊吧的呀]*$", re.I)
NO = re.compile(r"^(?:算了|不用了?|不要了?|取消|不了|别了|no|n)[!！。.~啊吧的呀]*$", re.I)


class Session:
    """handle() takes one inbound message and returns the outbound messages.

    Inbound:  {"type": "user", "text": ...}
              {"type": "confirm", "id": ..., "accept": true|false}
    Outbound: {"type": "reply", "text": ...}
              {"type": "confirm_request", "id": ..., "text": ...}
              {"type": "run", "args": [...], "summary": ...}   the window starts it
              {"type": "stop"}                                 the window stops its job
              {"type": "thinking"}  via on_wait, before the model is asked
    """

    def __init__(self, status=None, llm=None, last=None, on_wait=None, guide=None):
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

    def handle(self, message):
        kind = message.get("type") if isinstance(message, dict) else None
        if kind == "user":
            return self.on_user(str(message.get("text") or ""))
        if kind == "confirm":
            return self.on_confirm(message.get("id"), message.get("accept") is True)
        return [reply("收到了无法识别的消息。")]

    def on_user(self, text):
        if self.pending is not None:
            answer = text.strip()
            if YES.match(answer):
                return self.on_confirm(self.pending.id, True)
            if NO.match(answer):
                return self.on_confirm(self.pending.id, False)
        # Any other new request cancels an unanswered confirmation.
        self.pending = None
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
        if isinstance(found, intents.Reply):
            return [reply(found.text)]
        if found is None:
            if self.llm is None:
                return [reply(self.missed(FALLBACK))]
            if self.on_wait is not None:
                self.on_wait(dict(THINKING))
            answer = self.llm(text, self)
            if isinstance(answer, str):
                # The model may turn a sentence into a command, but not answer a usage question:
                # it has not read the documents.
                if (self.guide is not None and answer not in SHORTER
                        and intents.usage_question(text, found) is not None):
                    items, _ = self.guide.nearest(text)
                    answer = self.offer(CHOOSE, items) if items else UNKNOWN
                return [reply(self.missed(answer))]
            tool, args = answer
        else:
            tool, args = found.tool, found.args
        try:
            action = build_action(tool, args, self.last() if self.last is not None else None)
        except ToolError as exc:
            return [reply(str(exc))]
        reason = intents.doubt(text, understood=found is None) if tool in intents.STARTING_TOOLS else None
        if reason == "refused":
            return [reply(REFUSED)]
        return self.perform(action, reason)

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
            return [reply(self.status()[1])]
        if action.tool == "stop":
            return [{"type": "stop"}]  # The window says whether there was something to stop.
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
            return [{"type": "confirm_request", "id": self.pending.id, "text": text}]
        return self.start(action)

    def on_confirm(self, confirmation_id, accept):
        pending, self.pending = self.pending, None
        if pending is None or not isinstance(confirmation_id, str) or confirmation_id != pending.id:
            return [reply("这个确认已经过期了，请重新说一次要做什么。")]
        if not accept:
            return [reply("好的，不用了。")]
        pending.action.confirmed = True
        return self.start(pending.action)

    def start(self, action):
        # Follow-ups reuse the stage and count, never the 理智药 / 源石 amounts.
        args = dict(action.args)
        if action.tool == "fight":
            args = {k: v for k, v in args.items() if k in ("stage", "times") and v is not None}
        self.recent = intents.Intent(action.tool, args)
        return start(action)


def reply(text):
    return {"type": "reply", "text": text}


def start(action):
    # No 好的，开始… reply: the window shows the run as a card in the chat.
    return [{"type": "run", "args": action.command(), "summary": action.summary}]
