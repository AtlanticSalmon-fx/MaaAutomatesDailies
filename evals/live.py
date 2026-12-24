"""用真模型跑一遍问答，把每题的回答存下来给人看：

python evals/live.py --endpoint http://localhost:8787/api/ask --set dev --out live.json
"""

import argparse
import json
from pathlib import Path
import sys
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

from agent import knowledge as kb, llm  # noqa: E402
import questions  # noqa: E402
from run import right  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--endpoint", default=llm.ASK_ENDPOINT)
    parser.add_argument("--set", choices=("dev", "test"), default="dev")
    parser.add_argument("--limit", type=int, default=30, help="最多问几次，正式接口每台设备每天 30 次")
    parser.add_argument("--out", default="live.json")
    options = parser.parse_args()
    name = options.set.upper()
    # The unanswerable ones first: making things up is the worst failure.
    cases = [(q, []) for q in getattr(questions, "UNKNOWN_" + name)] + getattr(questions, name)
    library, results, asked, failures = kb.Library(ROOT), [], 0, 0
    status = {}

    def opener(request, timeout):
        try:
            response = urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            status["code"] = exc.code
            raise
        status["code"] = response.status
        return response

    ask = llm.make_asker(options.endpoint, opener)
    for question, answers in cases:
        passages, _ = library.lookup(question)
        row = {"question": question, "expected": answers}
        results.append(row)
        if not passages:
            row["result"] = "没查到资料，不问模型"
            continue
        if asked >= options.limit:
            row["result"] = "没问"
            continue
        asked += 1
        status.clear()
        started = time.time()
        answer = ask(question, passages)
        failures = failures + 1 if answer is None else 0
        row.update(result="失败" if answer is None else "回答" if answer[0] else "说没查到",
                   status=status.get("code"), seconds=round(time.time() - started, 1),
                   answer=answer and answer[0], used=answer and answer[1],
                   gold=[right(p, answers) for p in passages[:3]],
                   passages=[{"title": p.source + " " + p.title, "text": p.text} for p in passages[:3]])
        print(question, "→", row["result"], row["status"], row["seconds"], row["answer"] or "", flush=True)
        Path(options.out).write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        if failures == 3:
            sys.exit("连续 3 次失败，先查原因，不要把次数用完")


if __name__ == "__main__":
    main()
