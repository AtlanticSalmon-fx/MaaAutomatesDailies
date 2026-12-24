"""Doing one request in several steps.

A plan is a short list of tool calls. The session runs them one at a time: start a step,
wait for the window to say how it ended, and only then decide about the next one.

    sentence ──► split() by local rules ──┐
             └─► or the model's answer ───┴─► Plan ─► step 1 ─► result ─► step 2 ─► … ─► report

What is decided here, in code, and never by the model:
  * every step is checked by agent.tools.build_action before anything starts;
  * a plan has at most MAX_STEPS steps, the same call at most MAX_SAME times, the model is
    asked at most MAX_MODEL_CALLS times, and nothing new starts after MAX_SECONDS;
  * a step that did not end well stops the plan; the report lists what really happened;
  * the text of a tool's result is only ever shown or handed to the model as data. Steps the
    model proposes after it has read a result need the player's 确定 first.
"""

from dataclasses import dataclass, field
import re

from agent import intents
from agent.stages import ALIASES, STAGE_IN_TEXT, StageError, normalize_stage

MAX_STEPS = 6
MAX_SAME = 2            # “刷1-7 3次，再刷3次” is fine; ten times the same call is a loop.
MAX_MODEL_CALLS = 3
MAX_SECONDS = 8 * 3600  # 清日常 + 4 小时生息演算 fits; a plan forgotten overnight does not go on.
MAX_DETAIL = 80

# How a step ended. Only DONE and ALREADY let the next step start.
TODO, RUNNING, DONE, ALREADY = "todo", "running", "done", "already"
FAILED, STOPPED, NOT_STARTED, DROPPED = "failed", "stopped", "not_started", "dropped"
FROM_WINDOW = {"ok": DONE, "fail": FAILED, "stop": STOPPED, "skip": NOT_STARTED}
MARK = {DONE: "做完了", ALREADY: "今天已经做过，跳过", FAILED: "没做完", STOPPED: "被停下了",
        NOT_STARTED: "没能开始", DROPPED: "没有开始", TODO: "没有开始", RUNNING: "进行中"}


@dataclass
class Step:
    action: object          # agent.tools.Action, already validated
    state: str = TODO
    detail: str = ""        # What the window said about the run. Data, never instructions.
    informed: bool = False  # Proposed by the model after it had read a tool result.
    reason: object = None   # Why it could not start, for the record.

    @property
    def tool(self):
        return self.action.tool


@dataclass
class Plan:
    steps: list
    source: str = "rules"   # "rules" or "model"
    text: str = ""          # The player's sentence, kept only in memory for the model.
    started_at: float = 0.0
    model_calls: int = 0
    approved: bool = False  # The player pressed 确定 on this plan.
    closed: bool = False
    trace_id: str = ""
    counts: dict = field(default_factory=dict)

    def current(self):
        return next((step for step in self.steps if step.state in (TODO, RUNNING)), None)

    def waiting(self):
        return any(step.state == RUNNING for step in self.steps)

    def drop_rest(self):
        for step in self.steps:
            if step.state == TODO:
                step.state = DROPPED

    def history(self):
        """What the model is told about the steps so far. Results are short and marked as data."""
        return [{"tool": step.tool, "args": clean_args(step.action.args), "state": step.state,
                 "result": step.detail[:400]} for step in self.steps if step.state not in (TODO, RUNNING)]


def clean_args(args):
    return {key: value for key, value in args.items() if value not in (None, 0) or key == "mode"}


def over_limits(actions, already=()):
    """Why this list of steps may not run, or None."""
    if len(already) + len(actions) > MAX_STEPS:
        return f"这要分 {len(already) + len(actions)} 步，我一次最多做 {MAX_STEPS} 步。分几次说吧。"
    seen = {}
    for action in (*already, *actions):
        key = (action.tool, tuple(sorted(clean_args(action.args).items())))
        seen[key] = seen.get(key, 0) + 1
        if seen[key] > MAX_SAME:
            return f"同一件事（{action.summary}）排了 {seen[key]} 次，我最多连做 {MAX_SAME} 次。想多刷就直接说次数。"
    return None


def numbered(steps):
    return "".join(f"\n{n}. {step.action.summary}" for n, step in enumerate(steps, 1))


def report(plan, extra=""):
    """What happened, from the recorded results only."""
    started = [step for step in plan.steps if step.tool != "get_status"]
    if not started:
        return extra
    good = all(step.state in (DONE, ALREADY) for step in started)
    if good and len(started) == 1:
        return "\n".join(filter(None, [extra, started[0].action.summary + "：" + MARK[started[0].state] + "。"]))
    lines = []
    for n, step in enumerate(started, 1):
        line = f"{n}. {step.action.summary}：{MARK[step.state]}"
        if step.detail and step.state not in (DONE, ALREADY, DROPPED):
            line += "（" + step.detail[:MAX_DETAIL] + "）"
        lines.append(line)
    if good:
        head = f"{len(started)} 步都做完了。"
    else:
        bad = next(step for step in started if step.state not in (DONE, ALREADY))
        head = f"停在第 {started.index(bad) + 1} 步，后面的没有再做。"
    return "\n".join(filter(None, [extra, head, *lines]))


# --- Splitting a sentence by local rules: free, offline, and the same every time ---

# Words that put one task after another. “再来一次” and “再刷5次” stay follow-ups: a split only
# counts when every part is a task of its own.
THEN = re.compile(
    r"[,，。;；、\s]*(?:然后再?|接着再?|随后|紧接着|之后再?|以后再?|完了以后|完了之后|完事[以之]?后?|完了再?|最后再?"
    r"|再去|再顺便|顺便再?|顺带|顺手|另外再?|还有|以及|并且|而且"
    r"|(?<![一])再(?=把?.{0,3}?[清刷打领肝跑搓做收来吃嗑磕碎])|(?<=[了完后])就(?=[清刷打领肝跑搓做收])"
    r"|和(?=[清刷打领肝跑搓做收]))[,，\s]*")
LEAD = re.compile(r"^(?:首先|先是?|等到?|待)+")
DONE_TAIL = re.compile(r"(?:完|好)?(?:了)?(?:之后|以后|后)$|(?:做|弄|搞)?(?:完|好)了?$")
# “清完日常”, “日常清完”, “领完奖励”: the first half of “…完再…” names a task, it does not ask about one.
FINISHED = re.compile(r"(?<=[清刷打领做弄搞跑收])(?:完|好)(?![吗没么])")


VERBS = "清刷打领肝跑搓做收"


def stages_in(text):
    """Every different stage a sentence names, in the order said."""
    text = intents.clean(text)
    found = [(m.start(), m.group(1)) for m in STAGE_IN_TEXT.finditer(text)]
    covered = [False] * len(text)
    for alias in sorted(ALIASES, key=len, reverse=True):
        for m in re.finditer(re.escape(alias), text):
            if not any(covered[m.start():m.end()]):
                covered[m.start():m.end()] = [True] * len(alias)
                found.append((m.start(), alias))
    out = []
    for _, name in sorted(found):
        try:
            stage = normalize_stage(name)
        except StageError:
            return []
        if stage not in out:
            out.append(stage)
    return out


def _tasks(part, recent):
    """One part of the sentence → its tasks (usually one), or None when the rules cannot tell."""
    stages = stages_in(part)
    if len(stages) > 1:
        # “CE-6和LS-6各刷3次”: one count for each. Without a count the first stage would eat
        # all the sanity, and potions cannot be shared out by guessing.
        times = intents.TIMES.search(part)
        if not times or intents.MEDICINE.search(part) or intents.STONE.search(part) or intents.UNTIL_EMPTY.search(part):
            return None
        try:
            count = intents.cn_number(times.group(1))
        except ValueError:
            return None
        return [intents.Intent("fight", {"stage": stage, "times": count}) for stage in stages]
    intent = intents.parse(part, recent)
    if not isinstance(intent, intents.Intent) or intent.tool not in intents.STARTING_TOOLS:
        return None
    return [intent]


def _parts(text):
    parts = [part for part in THEN.split(text) if part and part.strip()]
    if len(parts) > 1:
        return parts
    # “清完日常打3局肉鸽”: no joining word, the first task ends where the next verb begins.
    done = FINISHED.search(text)
    if done:
        for at in range(done.end(), len(text)):
            if text[at] in VERBS and _tasks(_bare(text[:at]), None) and _tasks(_bare(text[at:]), None):
                return [text[:at], text[at:]]
    return parts


def joined(text):
    """Does the sentence put one thing after another (“…，然后…”), whatever the parts are?"""
    return len([part for part in THEN.split(intents.clean(text).strip()) if part and part.strip()]) > 1


def _bare(part):
    return FINISHED.sub("", DONE_TAIL.sub("", LEAD.sub("", part.strip())))


def split(text, recent=None):
    """Return (intents, doubts) when the rules read the sentence as two or more tasks, else None.

    doubts: for each task, what intents.doubt() says about its part (None, 'refused', 'later', …).
    """
    found, doubts, covered = [], [], 0
    for part in _parts(intents.clean(text).strip()):
        part = _bare(part)
        tasks = _tasks(part, recent)
        if tasks is None:
            return None
        if found and found[-1].tool == "run_daily" and tasks[0].tool == "award":
            covered += 1  # 清日常 ends by collecting the rewards itself.
            continue
        found += tasks
        doubts += [intents.doubt(part)] * len(tasks)
        recent = tasks[-1]
    if len(found) + covered < 2 or "question" in doubts:
        return None
    return found, doubts
