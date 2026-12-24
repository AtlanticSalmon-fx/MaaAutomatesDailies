"""Stage names the assistant accepts for one-off fights (Official server)."""

import re
import unicodedata


class StageError(ValueError):
    pass


# Everyday names players use for the usual farming stages.
ALIASES = {
    "狗粮": "LS-6",
    "经验": "LS-6",
    "经验书": "LS-6",
    "作战记录": "LS-6",
    "龙门币": "CE-6",
    "金币": "CE-6",
    "钱本": "CE-6",
    "红票": "AP-5",
    "采购凭证": "AP-5",
    "技能书": "CA-5",
    "技巧概要": "CA-5",
    "碳本": "SK-5",
    "碳素": "SK-5",
    "经验本": "LS-6",
    "狗粮本": "LS-6",
    "龙门币本": "CE-6",
    "红票本": "AP-5",
    "技能本": "CA-5",
    "技能书本": "CA-5",
    "碳素本": "SK-5",
}

# Highest open stage of each daily resource series.
RESOURCE_MAX = {"LS": 6, "CE": 6, "AP": 5, "CA": 5, "SK": 5}

MAIN_STAGE = re.compile(r"(?:[HS])?(\d{1,2})-(\d{1,2})")
RESOURCE_STAGE = re.compile(r"(LS|CE|AP|CA|SK)-(\d)")
CHIP_STAGE = re.compile(r"PR-([A-D])-([12])")

# Finds a stage inside a sentence such as "帮我刷1-7".
STAGE_IN_TEXT = re.compile(
    r"(?<![A-Za-z0-9])(PR-[A-D]-[12]|(?:LS|CE|AP|CA|SK)-\d|[HS]?\d{1,2}-\d{1,2})(?![0-9])",
    re.IGNORECASE,
)


def clean(text):
    """NFKC folds full-width letters and digits; every dash variant becomes '-'."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    return re.sub(r"[‐-―−－﹣ー](?=\s*[0-9A-Za-z])", "-", text)


def normalize_stage(text):
    """Return the MAA stage code for a name or alias, or raise StageError."""
    raw = clean(text).strip()
    if raw in ALIASES:
        return ALIASES[raw]
    code = re.sub(r"\s+", "", raw).upper()
    if MAIN_STAGE.fullmatch(code):
        chapter, number = (int(n) for n in MAIN_STAGE.fullmatch(code).groups())
        if chapter <= 15 and 1 <= number <= 30:
            return code
    match = RESOURCE_STAGE.fullmatch(code)
    if match and 1 <= int(match.group(2)) <= RESOURCE_MAX[match.group(1)]:
        return code
    if CHIP_STAGE.fullmatch(code):
        return code
    raise StageError(f"没认出关卡「{raw or '（空）'}」。可以说 1-7、CE-6、LS-6，或者“狗粮”“龙门币”。")


def find_stage(text):
    """Return the first stage named in a sentence, or None."""
    cleaned = clean(text)
    match = STAGE_IN_TEXT.search(cleaned)
    if match:
        return normalize_stage(match.group(1))
    for alias in sorted(ALIASES, key=len, reverse=True):
        if alias in cleaned:
            return ALIASES[alias]
    return None
