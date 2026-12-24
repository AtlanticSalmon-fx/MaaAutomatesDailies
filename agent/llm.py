"""Sentences the rules did not understand go to mad.kalts.it, which asks the model.

Only the sentence and the task last started in this chat are sent. The answer is a
tool call, checked again by agent.tools.build_action, or a short text reply.
Standard library only: the launcher's Python has no extra packages.
"""

import json
import urllib.error
import urllib.request

ENDPOINT = "https://mad.kalts.it/api/chat"
TIMEOUT_SECONDS = 20  # The server gives the model up to 15 s.
EXAMPLES = "常用说法不受影响，比如“清日常”“刷1-7用完理智”“打5局萨卡兹”。"
LIMIT = "今天交给模型理解的次数用完了，明天再试。" + EXAMPLES
OFFLINE = "这句我没听懂，也连不上 mad.kalts.it 请模型帮忙。" + EXAMPLES
UNCLEAR = "这句我没听懂。" + EXAMPLES


def make_llm(endpoint=ENDPOINT, opener=urllib.request.urlopen, timeout=TIMEOUT_SECONDS):
    """Return llm(text, session) for Session: (tool, args) or a reply string."""

    def llm(text, session):
        recent = getattr(session, "recent", None)
        payload = {"text": str(text)[:200],
                   "recent": {"tool": recent.tool, "args": recent.args} if recent is not None else None}
        request = urllib.request.Request(
            endpoint, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "MaaAutomatesDailies-chat"})
        try:
            with opener(request, timeout=timeout) as response:
                data = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return LIMIT if exc.code == 429 else UNCLEAR
        except (urllib.error.URLError, OSError, ValueError):
            return OFFLINE
        if not isinstance(data, dict):
            return UNCLEAR
        if isinstance(data.get("tool"), str) and isinstance(data.get("args", {}), dict):
            return data["tool"], data.get("args") or {}
        if isinstance(data.get("reply"), str) and data["reply"].strip():
            return data["reply"].strip()[:400]
        return UNCLEAR

    return llm
