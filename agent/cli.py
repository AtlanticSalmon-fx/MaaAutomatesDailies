"""Chat assistant entry.

JSON lines (default, used by the Windows chat window):
  one inbound message per stdin line, outbound messages one per stdout line.
  See agent.session.Session for the message types. A "run" message carries the
  run_daily.py arguments; the window starts that job like its own buttons do.

--repl: type in a terminal to try the rules. Runs are only printed, never started;
        after each one you say how it ended (回车 = 做完了, f = 失败, s = 被停下).
--trace: print the last steps the assistant took (see agent.trace), then exit.
"""

import argparse
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import faq  # noqa: E402
from agent import llm as llm_module  # noqa: E402
from agent import status as status_module  # noqa: E402
from agent import trace as trace_module  # noqa: E402
from agent.session import Session  # noqa: E402


def default_status():
    info = status_module.collect()
    return info, status_module.describe(info)


def saved_choices(config_path=None):
    """The launcher's last 集成战略 / 生息演算 choices from config.local.json, or {}."""
    from maa_config import CONFIG_FILE

    try:
        data = json.loads(Path(config_path or CONFIG_FILE).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def trace_path():
    from maa_config import STATE_DIR

    return Path(STATE_DIR) / "assistant" / "steps.jsonl"


def write_line(sink, message):
    sink.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sink.flush()


def json_lines(session, source=sys.stdin, sink=sys.stdout):
    session.on_wait = lambda message: write_line(sink, message)
    for line in source:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            message = None
        for out in session.handle(message):
            write_line(sink, out)


def repl(session, source=sys.stdin, sink=sys.stdout):
    def show(text):
        sink.write(text + "\n")
        sink.flush()

    show("MAD 助手（命令行试用，只显示要执行的命令，不会真的启动）。输入 q 退出。")
    while True:
        sink.write("你：")
        sink.flush()
        line = source.readline()
        if not line or line.strip().lower() in ("q", "quit", "exit"):
            return
        queue = session.handle({"type": "user", "text": line})
        while queue:
            out = queue.pop(0)
            if out["type"] == "reply":
                show("助手：" + out["text"])
            elif out["type"] == "run":
                show("[将执行] python " + " ".join(out["args"]))
                if session.running_plan() is not None:
                    sink.write("这一步结果（回车=做完了，f=失败，s=被停下）：")
                    sink.flush()
                    state = {"f": "fail", "s": "stop"}.get(source.readline().strip().lower(), "ok")
                    queue += session.handle({"type": "result", "state": state, "detail": "" if state == "ok" else "试用时填的结果"})
            elif out["type"] == "stop":
                show("[将停止当前任务]")
            elif out["type"] == "confirm_request":
                show("助手：" + out["text"] + "（y/n）")
                answer = source.readline().strip().lower()
                queue += session.handle({"type": "confirm", "id": out["id"], "accept": answer in ("y", "yes", "是", "确定")})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repl", action="store_true", help="interactive trial in a terminal")
    parser.add_argument("--offline", action="store_true", help="rules only, never ask the model")
    parser.add_argument("--trace", action="store_true", help="print the last recorded steps and exit")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    if args.trace:
        for record in trace_module.read(trace_path()):
            print(trace_module.describe(record))
        return 0
    session = Session(status=default_status, last=saved_choices,
                      llm=None if args.offline else llm_module.make_llm(),
                      guide=faq.Guide(),
                      # A trial in a terminal starts nothing, so it leaves no record either.
                      trace=trace_module.Trace(None if args.repl else trace_path()))
    (repl if args.repl else json_lines)(session)
    return 0


if __name__ == "__main__":
    sys.exit(main())
