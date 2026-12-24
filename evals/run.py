"""评测资料检索：python evals/run.py          只跑 DEV
                 python evals/run.py --test   连 TEST 一起跑

命中@k：排在前 k 的段落里，有一段包含答案原文。MRR：第一条正确段落名次的倒数，取平均。
"""

from collections import Counter
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

from agent import intents, knowledge as kb  # noqa: E402
import questions  # noqa: E402


def squeeze(text):
    return re.sub(r"\s+", "", text)


def right(chunk, answers):
    return any(squeeze(answer) in squeeze(chunk.text) for answer in answers)


def score(search, cases):
    """search(question) → chunks, best first."""
    ranks = []
    for question, answers in cases:
        found = search(question)
        ranks.append(next((i for i, chunk in enumerate(found, 1) if right(chunk, answers)), 0))
    n = len(cases)
    return {"hit1": sum(r == 1 for r in ranks) / n, "hit3": sum(0 < r <= 3 for r in ranks) / n,
            "mrr": sum(1 / r for r in ranks if r) / n, "ranks": ranks}


def show(name, search, sets):
    row = f"{name:26}"
    for cases in sets:
        s = score(search, cases)
        row += f" | {s['hit1'] * len(cases):3.0f}/{len(cases)} {s['hit3'] * len(cases):3.0f}/{len(cases)}  {s['mrr']:.2f}"
    print(row)


# --- The steps, each one change more than the last ---

def fixed_chunks(size=400, overlap=80):
    """The simplest cut: every `size` characters, no matter what the text says there."""
    out = []
    for source, title, text, url in documents():
        for start in range(0, len(text), size - overlap):
            out.append(kb.Chunk(source, title, text[start:start + size], url))
    return out


def documents():
    """The same material as kb.load(), joined back to one text per document."""
    whole = {}
    for c in kb.load(ROOT):
        key = (c.source, c.title.split(" › ")[0], c.url) if c.url else (c.source, c.source, "")
        heading = "" if whole.get(key, ("",))[-1] == c.title else c.title.split(" › ")[-1] + "\n"
        text = whole.get(key, ("", ""))[0] + heading + c.text + "\n"
        whole[key] = (text, c.title)
    return [(source, title, text, url) for (source, title, url), (text, _) in whole.items()]


def bm25(chunks, titles=True, synonyms=True):
    index = kb.Index(chunks if titles else [kb.Chunk(c.source, "", c.text, c.url) for c in chunks])

    def search(question, k=10):
        words = set(kb.tokens(kb.expand(question) if synonyms else question))
        order = sorted(range(len(chunks)), key=lambda i: (-index.bm25(words, i), i))
        return [chunks[i] for i in order[:k] if index.bm25(words, i) > 0]
    return search


def steps():
    chunks = kb.load(ROOT)
    index = kb.Index(chunks)
    return [
        ("每 400 字硬切", bm25(fixed_chunks(), synonyms=False)),
        ("按标题切", bm25(chunks, titles=False, synonyms=False)),
        ("+ 标题也算进正文", bm25(chunks, synonyms=False)),
        ("+ 同义词", bm25(chunks)),
        ("现在的 search()", lambda q: [c for c, _ in index.search(q, 10)]),
    ]


def outcome(library, question, answers=()):
    """What the player gets when the model cannot be reached (it can only do better at “没查到”)."""
    asked = intents.usage_question(question, intents.parse(question))
    passages, sure = library.lookup(question)
    if not asked or (asked == "maybe" and not sure):
        return "没走资料"       # a rule's own reply, or the model without documents, as before
    if not passages:
        return "说没查到"
    good = "对" if right(passages[0], answers) else "错"
    return ("直接答，" if sure else "说不确定，") + good


def show_outcomes(name, cases):
    counts = Counter(outcome(kb_library, *case) for case in cases)
    print(f"{name:12}" + "  ".join(f"{k} {counts[k]}" for k in
                                   ("直接答，对", "说不确定，对", "说没查到", "没走资料", "说不确定，错", "直接答，错")))


kb_library = kb.Library(ROOT)

if __name__ == "__main__":
    sets = [questions.DEV] + ([questions.TEST] if "--test" in sys.argv else [])
    everything = "".join(squeeze(c.text) for c in kb.load(ROOT))
    for question, answers in questions.DEV + questions.TEST:
        for answer in answers:
            assert squeeze(answer) in everything, (question, answer)
    print(f"{'':20}" + "".join(f" | {name} 命中@1 @3  MRR" for name in ("DEV", "TEST")[:len(sets)]))
    for name, search in steps():
        show(name, search, sets)

    print("\n整条路走一遍（不用模型，直接给出第一段原文）")
    for name in ("DEV", "TEST")[:len(sets)]:
        show_outcomes(name + " 有答案", getattr(questions, name))
        show_outcomes(name + " 没答案", [(q,) for q in getattr(questions, "UNKNOWN_" + name)])
