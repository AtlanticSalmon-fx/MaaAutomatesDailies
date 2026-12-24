"""Finds the passages of the bundled documents that answer a usage question.

Runs on this computer with the standard library only (the launcher's Python has no packages):
  load()    documents → chunks: one heading's text, cut near LIMIT characters
  tokens()  text → words: English words and numbers whole, Chinese as pairs of characters
  Index     BM25 ranking, plus how much of the question a chunk covers

  Library   what the session uses: the passages and how sure to be of them
"""

from collections import Counter
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parent.parent
MAA_DOCS = {  # file name → (title, page on docs.maa.plus)
    "faq": ("常见问题", "faq"), "connection": ("连接设置", "connection"),
    "install": ("下载与安装", "install"), "newbie": ("新手上路", "newbie"),
    "combat": ("理智作战", "introduction/combat"), "infrastructure": ("基建换班", "introduction/infrastructure"),
    "integrated-strategy": ("自动肉鸽", "introduction/integrated-strategy"),
    "recruit": ("自动公招", "introduction/recruit"), "credit": ("信用收支", "introduction/credit"),
    "rewards": ("领取奖励", "introduction/rewards"), "startup": ("开始唤醒", "introduction/startup"),
}
README_URL = "https://github.com/JohnSmith-dink/MaaAutomatesDailies#readme"
# Parts of the README for people who build MAD, not for players.
README_SKIP = ("从源码运行", "构建 Windows 发布包", "Code signing policy")
MAA_SKIP = ("运行库问题",)  # Only says to scroll up on the web page.
SHORTEST = 15        # Shorter pieces (“参阅连接设置。”) answer nothing.
LIMIT = 400          # Characters per chunk. A single longer paragraph or table row stays whole.
K1, B = 1.5, 0.75    # The usual BM25 settings.
OWN_BOOST = 1.5      # MAD's own documents first: MAA's describe buttons MAD does not have.
# How much of the question the best passage must mention. Chosen on the DEV questions in evals/.
FOUND = 10  # passages handed on; the server ranks them again, without it only the first 3 are shown
SURE = 0.35          # From here on: answer with it.
MAYBE = 0.2          # From here on: “没查到确切的说明，最接近的是…”. Below: “没查到”.


@dataclass(frozen=True)
class Chunk:
    source: str   # "MAD 说明", "MAD 报错说明" or "MAA 文档"
    title: str    # “常见问题 › 连接错误 › 重启电脑”
    text: str
    url: str = ""


# --- 1. Documents → chunks ---

def clean(markdown):
    """Markdown → plain text that reads well in a chat bubble."""
    text = re.sub(r"\A---\n.*?\n---\n", "", markdown, flags=re.S)         # front matter
    text = re.sub(r"<!--.*?-->|<sup>.*?</sup>", "", text, flags=re.S)
    text = re.sub(r"^\s*:{3,}.*$", "", text, flags=re.M)                  # ::: tip boxes
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                      # pictures
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)                  # links keep their words
    text = re.sub(r"^\s*\|[\s:|-]+\|\s*$", "", text, flags=re.M)          # table rulers
    text = re.sub(r"~~.*?~~|&emsp;|<br>", "", text)
    return re.sub(r"\*\*|__|`", "", text)


def sections(text, title):
    """Yield (heading path, body). The path is what tells “重启电脑” of 连接错误 from any other."""
    path, body = [(0, title)], []
    for line in text.splitlines():
        heading = re.match(r"(#{1,6})\s+(.+)", line)
        if not heading:
            body.append(line)
            continue
        yield " › ".join(name for _, name in path), "\n".join(body)
        level, body = len(heading.group(1)), []
        # The first-level heading only repeats the document's title.
        path = [item for item in path if item[0] < max(level, 1)]
        if level > 1:
            path.append((level, heading.group(2).strip()))
    yield " › ".join(name for _, name in path), "\n".join(body)


def split(body, limit=LIMIT):
    """Pack whole paragraphs, list items and table rows into pieces of about `limit` characters."""
    piece = ""
    for block in re.split(r"\n\s*\n|\n(?=\s*(?:[-*]|\d+\.)\s|\|)", body):
        block = block.strip("\n")
        if not block.strip():
            continue
        if piece and len(piece) + len(block) > limit:
            yield piece
            piece = ""
        piece += ("\n" if piece else "") + block
    if piece:
        yield piece


def chunks_of(markdown, source, title, url, skip=()):
    for path, body in sections(clean(markdown), title):
        if not any(part in path for part in skip):
            for piece in split(body):
                if len(piece) >= SHORTEST:
                    yield Chunk(source, path, piece.strip(), url)


def load(root=ROOT):
    """All chunks. A missing file is left out: the assistant must still start."""
    found = []
    # Source tree: README.md beside agent/. Installed: one folder up.
    for readme in (root / "README.md", root.parent / "README.md"):
        if readme.is_file():
            found += chunks_of(readme.read_text(encoding="utf-8"), "MAD 说明", "MAD", README_URL, README_SKIP)
            break
    try:
        messages = json.loads((root / "messages.json").read_text(encoding="utf-8"))
        found += [Chunk("MAD 报错说明", item["title"], item["advice"]) for item in messages.values()]
    except (OSError, ValueError, KeyError, AttributeError):
        pass
    for name, (title, page) in MAA_DOCS.items():
        file = root / "knowledge" / "maa" / (name + ".md")
        if file.is_file():
            url = f"https://docs.maa.plus/zh-cn/manual/{page}.html"
            found += chunks_of(file.read_text(encoding="utf-8"), "MAA 文档", title, url, MAA_SKIP)
    return found


# --- 2. Text → words ---

# Question words say nothing about the subject.
STOP = re.compile(r"怎么办|怎么回事|怎么样|怎么|怎样|如何|为什么|为啥|什么|是不是|有没有|没有|能不能|可不可以|可以|应该|请问|一下"
                  r"|[的了吗呢啊呀吧嘛么我你它他就都也还又很是有在把被给让会要]")
# What players say → what the documents say.
SYNONYMS = {"闪退": "无法运行", "打不开": "无法运行", "崩溃": "闪退", "连不上": "连接错误 无法 连接模拟器", "连接不上": "连接错误 无法 连接模拟器", "肉鸽": "集成战略",
            "集成战略": "肉鸽", "体力": "理智", "自启": "自动运行", "开机启动": "开机后自动运行", "病毒": "误报 杀毒软件",
            "杀软": "杀毒软件", "卡住": "没完成 失败", "很卡": "卡顿", "掉线": "连接中断", "win7": "windows 7", "win10": "windows 10", "win11": "windows 11",
            "石头": "源石", "端口号": "端口", "日志文件": "日志", "c盘": "解压 路径", "报毒": "误报 杀毒软件"}


def tokens(text):
    text = STOP.sub(" ", text.lower())
    words = re.findall(r"\d+(?:[-.]\d+)+|[a-z]+|\d+", text)
    for run in re.findall(r"[\u4e00-\u9fff]+", text):
        words += [run[i:i + 2] for i in range(len(run) - 1)] or [run]
    return words


def expand(question):
    return " ".join([question] + [more for word, more in SYNONYMS.items() if word in question.lower()])


# --- 3. Ranking ---

class Index:
    def __init__(self, chunks):
        self.chunks = list(chunks)
        # The heading counts as text: often only the heading names the problem.
        self.counts = [Counter(tokens(c.title + "\n" + c.text)) for c in self.chunks]
        self.lengths = [sum(count.values()) for count in self.counts]
        self.average = sum(self.lengths) / max(len(self.lengths), 1)
        self.holders = Counter(word for count in self.counts for word in count)  # chunks with this word

    def idf(self, word):
        """Rare words weigh more: “Nahimic” tells more than “模拟器”."""
        n = self.holders[word]
        return math.log(1 + (len(self.chunks) - n + 0.5) / (n + 0.5))

    def bm25(self, words, i):
        count, score = self.counts[i], 0.0
        for word in words:
            tf = count[word]
            if tf:
                size = 1 - B + B * self.lengths[i] / self.average
                score += self.idf(word) * tf * (K1 + 1) / (tf + K1 * size)
        return score

    def coverage(self, words, i):
        """0 to 1: the share of the question's weight that this chunk mentions at all."""
        total = sum(self.idf(word) for word in words)
        return sum(self.idf(word) for word in words if self.counts[i][word]) / total if total else 0.0

    def search(self, question, k=3):
        """[(chunk, coverage)], best BM25 score first."""
        words = set(tokens(expand(question)))
        scored = [(self.bm25(words, i) * (1 if chunk.source == "MAA 文档" else OWN_BOOST), i)
                  for i, chunk in enumerate(self.chunks)]
        best = sorted((pair for pair in scored if pair[0] > 0), key=lambda pair: (-pair[0], pair[1]))[:k]
        return [(self.chunks[i], self.coverage(words, i)) for _, i in best]


# --- 4. For the session ---

class Library:
    """Reads the documents at the first question, so commands stay as fast as before."""

    def __init__(self, root=ROOT):
        self.root = root
        self.index = None

    def chunks(self):
        if self.index is None:
            self.index = Index(load(self.root))
        return self.index.chunks

    def search(self, question, k):
        self.chunks()
        return self.index.search(question, k)

    def lookup(self, question):
        """(passages, sure). No passages: the documents do not cover the question."""
        found = self.search(question, FOUND)
        if not found or found[0][1] < MAYBE:
            return [], False
        return [chunk for chunk, _ in found], found[0][1] >= SURE


def squeeze(text):
    """Without spaces and line breaks, to find a sentence again."""
    return re.sub(r"\s+", "", text)


def cite(chunks):
    """来源 lines, each document section once."""
    lines = []
    for chunk in chunks:
        line = f"{chunk.source}《{chunk.title}》" + (" " + chunk.url if chunk.url else "")
        if line not in lines:
            lines.append(line)
    text = "来源：" + "\n".join(lines)
    if any(chunk.source == "MAA 文档" for chunk in chunks):
        text += "\n（MAA 文档说的是 MAA 自己的窗口，MAD 里不一定有同名按钮。）"
    return text
