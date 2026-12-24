"""Spending rules enforced in code, never by prompt.

Potions and Originite Prime are only used after the player presses Confirm in
the chat window. The confirmation id is random and single-use, so neither the
local rules nor a language model can produce it.
"""

from dataclasses import dataclass
import secrets


MAX_TIMES = 999
MAX_ITEMS = 99


class GuardError(ValueError):
    pass


def check_counts(times, medicine, stone):
    if times is not None and not (type(times) is int and 1 <= times <= MAX_TIMES):
        raise GuardError(f"次数要在 1 到 {MAX_TIMES} 之间。")
    for label, value in (("理智药", medicine), ("源石", stone)):
        if not (type(value) is int and 0 <= value <= MAX_ITEMS):
            raise GuardError(f"{label}数量要在 0 到 {MAX_ITEMS} 之间。")


def needs_confirmation(medicine, stone):
    return medicine > 0 or stone > 0


def confirmation_text(stage, times, medicine, stone):
    return spending_text(stage, times, medicine, stone) + "确定吗？"


def spending_text(stage, times, medicine, stone):
    spend = []
    if medicine:
        spend.append(f"最多 {medicine} 瓶理智药")
    if stone:
        spend.append(f"最多 {stone} 颗源石")
    count = f"{times} 次" if times else "到理智用完"
    text = f"刷 {stage} {count}，会用掉" + "和".join(spend) + "。"
    if stone:
        text += "源石用掉后无法找回。"
    return text


@dataclass
class PendingConfirmation:
    id: str
    action: object


def new_confirmation(action):
    return PendingConfirmation(secrets.token_hex(8), action)
