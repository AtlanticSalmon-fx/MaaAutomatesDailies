"""A readable record of what the assistant did, step by step, for finding mistakes.

One JSON object per line. It holds the tools, their arguments, how each step ended and why the
assistant went on or stopped. It never holds what the player typed, what the model wrote, or
the text of a tool's result: those can contain anything.
"""

from datetime import datetime, timezone
import json
from pathlib import Path

MAX_BYTES = 200_000   # About two thousand events; the older half is dropped beyond that.
KEEP = ("plan", "event", "source", "steps", "step", "tool", "args", "state", "reason", "calls", "seconds")
LABELS = {
    "plan": "新计划", "ask": "先问玩家", "approved": "玩家点了确定", "declined": "玩家没同意",
    "start": "开始", "result": "结果", "skip": "跳过", "look": "查状态", "model": "问模型",
    "refuse": "没有执行", "stop": "停下", "end": "结束",
}


class Trace:
    """events: the records of this chat, in memory. path: also appended to this file."""

    def __init__(self, path=None, clock=None):
        self.path = Path(path) if path else None
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.events = []

    def add(self, event, **fields):
        record = {"time": self.clock().isoformat(timespec="seconds"), "event": event}
        record.update({key: value for key, value in fields.items() if key in KEEP and value not in (None, "")})
        self.events.append(record)
        del self.events[:-200]
        if self.path is not None:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                if self.path.exists() and self.path.stat().st_size > MAX_BYTES:
                    kept = self.path.read_bytes()[-MAX_BYTES // 2:].split(b"\n", 1)[-1]  # Whole lines only.
                    self.path.write_bytes(kept)
                with self.path.open("a", encoding="utf-8") as sink:
                    sink.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
            except OSError:
                pass  # A record that cannot be written must not break the chat.
        return record


def describe(record):
    """One record as a line a person can read."""
    parts = [record.get("time", "")[11:19], record.get("plan", ""), LABELS.get(record.get("event"), record.get("event", "?"))]
    if "steps" in record:
        parts.append("；".join(f"{n}. {call}" for n, call in enumerate(record["steps"], 1)))
    if "step" in record:
        parts.append(f"第 {record['step']} 步")
    if "tool" in record:
        args = record.get("args") or {}
        parts.append(record["tool"] + ("(" + ", ".join(f"{k}={v}" for k, v in args.items()) + ")" if args else ""))
    for key, label in (("source", "来自"), ("state", "状态"), ("reason", "原因"), ("calls", "第几次问模型"), ("seconds", "用时秒")):
        if key in record:
            parts.append(f"{label} {record[key]}")
    return "  ".join(str(part) for part in parts if part != "")


def read(path, last=40):
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-last:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out
