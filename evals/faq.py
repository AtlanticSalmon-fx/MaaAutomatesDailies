"""把题目原样交给助手（不联网），看玩家会得到什么：

python evals/faq.py            # 只跑练习题
python evals/faq.py --sealed   # 跑封存题，做法定下之后只跑一次

有标准答案的题，答案里引用了事先标好的那条常见问题才算对。
"""

from collections import Counter
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

from agent import faq, session  # noqa: E402
import questions  # noqa: E402

guide = faq.Guide(ROOT)


def ask(question):
    """(kind, titles, text): 直接答 / 列出几条 / 说没查到 / 交给原来的助手."""
    asked = []
    chat = session.Session(llm=lambda text, s: asked.append(text) or "", guide=guide)
    out = chat.handle({"type": "user", "text": question})[0]
    text = out.get("text", "")
    if chat.choices:
        return "列出几条", [item.title for item in chat.choices], text
    if text == session.UNKNOWN:
        return "说没查到", [], text
    title = next((e.ask for e in guide.entries if text and guide.item(e).text == text), None)
    return ("直接答", [title], text) if title else ("交给原来的助手", [], text)


PRACTICE = ("DEV", "TEST", "REAL", "SEALED", "REAL2")  # SEALED has been seen since, so it is practice now.


def main():
    sealed = "--sealed" in sys.argv
    names = ("SEALED2", "UNKNOWN_SEALED2") if sealed else PRACTICE + tuple("UNKNOWN_" + name for name in PRACTICE)
    for name in names:
        counts = Counter()
        for case in getattr(questions, name):
            question, answers = (case, []) if isinstance(case, str) else case
            kind, titles, _ = ask(question)
            # DEV, TEST and REAL are labelled with sentences of the documents, not with entries.
            if titles and name not in ("DEV", "TEST", "REAL"):
                kind += "，对" if set(titles) & set(answers) else "，错"
            counts[kind] += 1
            print(f"{question} → {kind} {' / '.join(titles)}")
        print(f"== {name}: " + "  ".join(f"{k} {n}" for k, n in counts.items()) + "\n")


if __name__ == "__main__":
    main()
