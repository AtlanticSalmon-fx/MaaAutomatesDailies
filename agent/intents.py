"""Local rules for the frequent requests. A match costs nothing and works offline."""

from dataclasses import dataclass, field
import re

from agent.stages import ALIASES, STAGE_IN_TEXT, StageError, clean, find_stage


@dataclass
class Intent:
    tool: str
    args: dict = field(default_factory=dict)


@dataclass
class Reply:
    """A rule matched but the request needs a question back, or it is a help request."""
    text: str


HELP = ("我现在会做这几件事：\n"
        "· 清日常：说“帮我清日常”\n"
        "· 刷图：说“刷1-7用完理智”“CE-6 打3次”“刷狗粮”\n"
        "· 领奖励：说“领一下奖励”\n"
        "· 集成战略：说“打5局萨卡兹刷源石锭”，没说的按上次的选择\n"
        "· 生息演算：说“刷2小时生息演算”\n"
        "· 连着做几件事：说“先领奖励，再刷1-7用完理智”，前一步没做完，后面的不会开始\n"
        "· 查状态：说“今天日常做完了吗”\n"
        "· 停止：说“停”\n"
        "· 使用问题：说“模拟器连不上怎么办”“日志在哪”，我去查说明，查不到会直说\n"
        "默认不吃理智药、不碎源石；要用的话请直接说数量，比如“吃2瓶药刷1-7”，我会先让你确认。")

CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4,
             "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
NUMBER = r"(\d{1,3}|[零〇一二两三四五六七八九十百]{1,4})"

STOP = re.compile(r"^(停|停止|停下|停下来|暂停|别刷了|不刷了|不要刷了|取消|stop)[!！。.~]*$"
                  r"|停止|停一下|先停|中止|终止|别刷了|不刷了|别跑了|不跑了|别打了|不打了", re.I)
STATUS = re.compile(r"状态|做完了[吗没]|清完了[吗没]|完成了[吗没]|做了[吗没]|进度|怎么样了|还剩多少理智|剩多少理智|理智还剩|多少理智"
                    r"|跑完了[吗没]|打完了[吗没]|刷完了[吗没]|在跑[吗没]|还在跑|干了[啥什么]|做了[啥什么]|在干[吗嘛啥什么]")
# “今天日常弄完没”: finished yet? Only at the end of a clause, so “清完没清的” is not a question.
DONE_YET = re.compile(r"(?:清|弄|搞|做|打|跑|刷|领|收)(?:完|好|了)+(?:没有?|吗|么|嘛|\?)[啊呀]?(?=$|[?!。,\s])")
HELP_RE = re.compile(r"^(帮助|help|\?|？|你能做什么|你会什么|能做什么|怎么用)[?？!！。]*$", re.I)
DAILY = re.compile(r"日常|每日|一键清|一键做")
UNTIL_EMPTY = re.compile(r"用完理智|理智用完|清空理智|理智清空|刷完理智|理智刷完|清理智|刷空|全部理智|所有理智")
TIMES = re.compile(NUMBER + r"\s*(?:次|把|遍|轮|回)")
FIGHT_VERB = re.compile(r"刷|打|肝|跑|搓|作战")
NO_MEDICINE = re.compile(r"(?:不|别|不要|不用|不能)(?:吃|用|喝)?(?:理智)?药")
NO_STONE = re.compile(r"(?:不|别|不要|不用|不能)(?:碎|用|吃)?(?:源)?石")
MEDICINE = re.compile(r"(?:吃|用|喝|嗑|磕)\s*" + NUMBER + r"?\s*(?:瓶|个|支)?\s*(?:理智)?药")
STONE = re.compile(r"(?:碎|用|吃|砸)\s*" + NUMBER + r"?\s*(?:颗|个|块)?\s*(?:源)?石")
AWARD = re.compile(r"领(?:取|一下|下|个)?(?:任务)?奖励|领奖|收(?:一下)?邮件|领(?:一下)?邮件"
                   r"|奖励(?:先|都|也|给我|帮我)*(?:领|收)(?![了完过]?[吗没么])")  # “把奖励领了”, “奖励先领掉”
# 集成战略: theme nicknames → MAA theme codes (run_daily.ROGUE_THEMES).
ROGUE_THEME_WORDS = {"傀影": "Phantom", "猩红孤钻": "Phantom", "水月": "Mizuki", "深蓝之树": "Mizuki",
                     "萨米": "Sami", "银凇": "Sami", "萨卡兹": "Sarkaz", "无终奇语": "Sarkaz",
                     "界园": "JieGarden", "岁": "JieGarden", "黑流": "BlackFlow"}
ROGUE = re.compile(r"集成战略|肉鸽|roguelike|傀影|猩红孤钻|水月|深蓝之树|萨米|银凇|萨卡兹|无终奇语|界园|黑流|源石锭|凹开局", re.I)
ROGUE_RUNS = re.compile(NUMBER + r"\s*(?:局|把|次|轮)")
ROGUE_MODE_WORDS = ((re.compile(r"源石锭|投资|刷锭"), 1), (re.compile(r"凹开局|开局"), 4),
                    (re.compile(r"等级|刷级|升级|蚀刻章"), 0))
RECLAIM = re.compile(r"生息演算|生息|沙洲")
RECLAIM_HOURS = re.compile(NUMBER + r"\s*(?:个)?\s*(?:小时|钟头)")
RECLAIM_MODE_WORDS = ((re.compile(r"做道具|制作|荧光棒|造"), 1), (re.compile(r"进出|关卡"), 0))

# Follow-ups on the last thing started in this chat.
AGAIN = re.compile(r"^(?:再来|再来一?[次遍把局轮]|再[刷打跑搓]一?[次遍把局轮下]|一样的?再来一?[次遍]?|同上|again)[!！。.~吧]*$", re.I)
MORE = re.compile(r"再\s*(?:刷|打|来|跑|搓)?\s*" + NUMBER + r"\s*(?:次|把|遍|轮|回|局)")
MORE_HOURS = re.compile(r"再\s*(?:刷|来|跑)?\s*" + NUMBER + r"\s*(?:个)?\s*(?:小时|钟头)")
CHANGE = re.compile(r"^(?:换成|改成|换到|改到|换|改)\s*(.+?)[吧呢!！。.~]*$")
# Parts of 清日常 that cannot run on their own, and things the assistant cannot do at all.
PART_OF_DAILY = re.compile(r"基建|公招|公开招募|信用商店|商店|收菜|线索|无人机|换班")
UNSUPPORTED = re.compile(r"抽卡|寻访|十连|单抽|氪金|充值|买皮肤")

# A sentence can name a task without asking for it now: “不要清日常”, “明天清日常”, “日常要多久”.
# doubt() says so, and the session then asks instead of starting.
STARTING_TOOLS = frozenset(("run_daily", "fight", "award", "rogue", "reclaim"))
# “别吃药” only limits the task, and “别忘了清日常” does ask for it.
NOT_A_REFUSAL = re.compile(
    r"(?:不要|不用|不能|不许|别|不)[吃用喝嗑磕碎砸]*(?:理智|源)?(?:药|石头?)"
    r"|(?:药|石头?)(?:都|也|就)?(?:不要|别|不)[吃用喝嗑磕碎]*"
    r"|(?:别|不要)忘了?|(?:别|不要)停")
GREETING = re.compile(r"(?:早上|上午|中午|下午|晚上)好")
POLITE = re.compile(r"能不能|可不可以|(?:可以|能)(?=.*(?:帮|给我|替我))|(?:好不好|行不行|好吗|行吗|可以吗)[?!。]*$")
REFUSAL = re.compile(r"(?:(?<!要)不要|不用|不必|不想|不需要|别|甭|先不|不许|不准|取消)(?:再|去|给我|帮我|自动|现在|今天)*"
                     r"(?:清|刷|打|做|领|跑|肝|搓|弄|搞|开始|日常|肉鸽|集成战略|生息)|(?<![清刷打做领跑])不(?:清|刷|打|做|领|跑)")
LATER = re.compile(
    r"(?<![清刷打做领跑肝搓玩挂])一会儿?|明天|明早|明晚|后天|今晚|待会|等会|等下|等一下|过一会|过会|晚点|晚些|稍后|回头|以后|每天|下周|周末"
    r"|(?:周|星期|礼拜)[一二三四五六日天]"
    r"|(?<![-\d])(?:\d{1,2}|十[一二]?|[二两三四五六七八九])\s*点(?:钟|半|整|\d{1,2}分?)?"
    r"|(?:凌晨|早上|上午|中午|下午|晚上)一点|\d{1,2}:\d{2}"
    r"|(?:分钟|小时|钟头)(?:之后|以后|后)|(?:等|到).{1,10}再|(?:[了完]|之后|以后)再(?![来次])")
# “我在刷1-7”, “今天清日常了”: tells what is going on, not what to do.
TELLING = re.compile(r"(?<!现)在[清刷打做领跑]|^(?!.*(?:该|要|得|可以|能|开始)).*(?:日常|奖励|邮件|肉鸽|集成战略|演算|\d)了[!。]*$")
QUESTION = re.compile(r"[?]$|(?:吗|(?<!什)么|没|没有|呢)[啊呀]?[?!。]*$|为什么|为啥|怎么|多少|几点|是不是|有没有|要不要|该不该|(.)不\1")
# Questions about installing and using MAD, for the bundled documents.
HOW = re.compile(r"怎么|怎样|如何|为什么|为啥|咋|哪[里儿个些]|[在去]哪|什么|多久|多少|几点|会不会|能不能|是不是|有没有|要不要|[吗么呢?]\s*$")
TROUBLE = re.compile(r"连不上|连接不上|连不了|闪退|崩溃|报错|报毒|出错|错误|异常|失败|打不开|启动不了|黑屏|白屏|卡住|卡死|[会老总]卡|没反应|不动|识别不"
                     r"|缺失|缺少|误报|悲报|掉线|掉登录|乱码|打不了|用不了|自己暂停")
SUBJECT = re.compile(r"模拟器|mumu|雷电|蓝叠|adb|maa|mad|启动器|安装|装|下载|更新|升级|配置|设置|日志|诊断|通知|弹窗|分辨率|端口|权限|管理员"
                     r"|杀毒|病毒|运行库|win|系统|窗口|截图|自动运行|自动跑|定时|开机|睡眠|登录|账号|密码|隐私|上传|加速器|网络|手机|电脑", re.I)
REQUEST = re.compile(r"(?<!会)(?:帮我|给我|替我)|帮忙|麻烦")
WHY = re.compile(r"为什么|为啥|怎么办|怎么回事|咋")
ASKS_WHERE = re.compile(r"怎么|如何|哪|为什么|为啥")
# “怎么又卡了，停”: whatever else is said, this asks to stop now.
STOP_NOW = re.compile(r"(?:^|[,，。!！\s])(?:快|先|赶紧|给我)?(?:停|停下|停一下|停止|别跑|别打|别刷)(?:吧|了|掉|来)?[!！。.\s]*$")
# “如果出错了告诉我” is a condition of the task, not a problem the player has.
CONDITION = re.compile(r"如果|要是|万一|(?:别|不要)(?:再|又)?(?:卡|出错|报错)")
COMPLAINT = re.compile(WHY.pattern + r"|老是|总是|怎么解决|求助|求解|问题|闪退|出错|报错|异常|卡[在住死]")


def may_ask(text, found):
    """May a written answer (agent.faq) come before what parse() made of the sentence?

    The entries are strict themselves; this only keeps commands from being answered instead of done.
    """
    text = clean(text).strip()
    trouble, how = TROUBLE.search(text), HOW.search(text)
    if STOP_NOW.search(text):
        return False
    if isinstance(found, Intent):
        if REQUEST.search(text) or CONDITION.search(text):
            return False
        if found.tool == "stop":
            return bool(trouble)
        if found.tool == "get_status":
            return bool(trouble or ASKS_WHERE.search(text))  # “今天日常没跑完吗” wants the status.
        return bool((trouble or how) and doubt(text))
    return True


def usage_question(text, found):
    """Is this a question about using MAD? found is what parse() made of it.

    Returns None (no), "maybe" (only if the documents are sure; otherwise what parse() said
    stands) or "yes" (nothing else handles it).
    """
    if isinstance(found, Reply):
        return None
    text = clean(text).strip()
    trouble, how = TROUBLE.search(text), HOW.search(text)
    if STOP_NOW.search(text) or (REQUEST.search(text) and not trouble):
        return None
    if isinstance(found, Intent) and (REQUEST.search(text) or CONDITION.search(text)):
        return None
    if isinstance(found, Intent) and found.tool in STARTING_TOOLS and COMPLAINT.search(text) and doubt(text):
        return "yes"  # “肉鸽老是选预选” does not ask for another run.
    if not (trouble or how):
        return "maybe" if found is None and SUBJECT.search(text) else None
    subject = SUBJECT.search(text)
    if STAGE_IN_TEXT.search(text) and not (trouble or subject):
        return None  # “CE-6今天开吗” is about the game.
    if isinstance(found, Intent):
        if found.tool in ("stop", "get_status"):
            # A sentence that may mean “stop now” must stop, unless it plainly asks for a reason.
            return "maybe" if trouble and WHY.search(text) else None
        return "maybe" if how and doubt(text) else None
    return "yes" if trouble or subject else "maybe"


# Words that carry no meaning of their own next to a task. Anything else left over means the
# sentence says more than the rules understood.
FILLER = re.compile(
    r"[换改][成到]?|帮我|帮忙|给我|替我|麻烦你?|谢谢你?|拜托|辛苦|助手|一下子?|现在|马上|立刻|赶紧|赶快|快点?|今天|今日|开始|直接|随便"
    r"|一会儿?|没?(?:体力|理智)|满|(?:没|缺)钱了?|不够[用了]?|任务|奖励|邮件|全部|关卡|模式|小时|分钟|然后|顺便"
    r"|[请我你您把将给来去先再就都也还要想用到点些多个下会儿的了吧呗啊呀哦喔嘛呢吗哈啦清做弄搞领取收开刷打肝跑搓挂干两一次把遍轮回局凹个级本里子在]"
    r"|[\s,，。.!！?？~、:：;；…]")


def doubt(text, understood=False):
    """Why a matched task should not simply start: 'refused', 'later', 'question', 'unsure' or None.

    understood: the model picked the task after reading the whole sentence, so words the rules
    do not know are no reason to ask.
    """
    text = GREETING.sub("", NOT_A_REFUSAL.sub("", clean(text))).strip()
    if REFUSAL.search(text):
        return "refused"
    if LATER.search(text):
        return "later"
    asked = POLITE.sub("", text)
    if asked != text:
        asked = re.sub(r"[吗么]?[?!。]*$", "", asked)  # “能帮我清日常吗” is a request.
    if QUESTION.search(asked):
        return "question"
    if TELLING.search(text):
        return "unsure"
    return None if understood or not _leftover(asked) else "unsure"


def _leftover(text):
    for pattern in (STAGE_IN_TEXT, UNTIL_EMPTY, DAILY, AWARD, MEDICINE, STONE, RECLAIM_HOURS, ROGUE_RUNS, TIMES, ROGUE, RECLAIM):
        text = pattern.sub("", text)
    for word in sorted((*ALIASES, *ROGUE_THEME_WORDS), key=len, reverse=True):
        text = text.replace(word, "")
    for pattern, _ in ROGUE_MODE_WORDS + RECLAIM_MODE_WORDS:
        text = pattern.sub("", text)
    return FILLER.sub("", text)


def cn_number(text):
    """Parse 1-999 written as digits or as Chinese numerals."""
    if text.isdigit():
        return int(text)
    total, current = 0, 0
    for char in text:
        if char in CN_DIGITS:
            current = CN_DIGITS[char]
        elif char == "十":
            total += (current or 1) * 10
            current = 0
        elif char == "百":
            total += (current or 1) * 100
            current = 0
        else:
            raise ValueError(text)
    return total + current


def _count(pattern, text, negation):
    """None if not mentioned, 0 if refused, a number, or 'ask' when the amount is missing."""
    if negation.search(text):
        return 0
    match = pattern.search(text)
    if not match:
        return None
    if match.group(1) is None:
        return "ask"
    return cn_number(match.group(1))


def parse(text, recent=None):
    """Return Intent, Reply, or None when no rule matches (then the model may try).
    Whether a matched task may start at once is up to doubt().

    recent: the Intent last started in this chat, for “再来一次”“再刷5次”“换成CE-6”.
    """
    text = clean(text).strip()
    if not text:
        return None
    if HELP_RE.match(text):
        return Reply(HELP)
    if STOP.search(text):
        return Intent("stop")
    if STATUS.search(text) or DONE_YET.search(text):
        return Intent("get_status")
    try:
        follow = _follow_up(text, recent)
    except StageError as exc:
        return Reply(str(exc))
    if follow is not None:
        return follow
    if RECLAIM.search(text):
        return _reclaim(text)
    if ROGUE.search(text):
        return _rogue(text)
    if AWARD.search(text) and not DAILY.search(text):
        return Intent("award")
    try:
        stage = find_stage(text)
    except StageError as exc:
        return Reply(str(exc))
    if stage is None:
        if DAILY.search(text):
            return Intent("run_daily")
        if UNTIL_EMPTY.search(text) or (FIGHT_VERB.search(text) and TIMES.search(text)):
            # “清理智”“刷10次” without a stage: the stage fought last in this chat, else ask.
            if recent is None or recent.tool != "fight":
                return Reply("刷哪一关？比如“刷1-7用完理智”“CE-6 打3次”。")
            stage = recent.args["stage"]
        elif PART_OF_DAILY.search(text):
            return Reply("基建、公招、信用商店都在清日常里，说“清日常”会一起做；单独做其中一项暂时还不支持。")
        elif UNSUPPORTED.search(text):
            return Reply("抽卡、寻访这些我不会做，得你自己来。")
        else:
            return None
    if DAILY.search(text):
        return Reply("这句我没完全听懂。要连着做，可以说“先清日常，再刷" + stage + "”。")
    if not (FIGHT_VERB.search(text) or UNTIL_EMPTY.search(text) or TIMES.search(text)
            or len(text) <= len(stage) + 2):
        return None
    args = {"stage": stage}
    times = TIMES.search(text)
    if times and not UNTIL_EMPTY.search(text):
        args["times"] = cn_number(times.group(1))
    medicine = _count(MEDICINE, text, NO_MEDICINE)
    stone = _count(STONE, text, NO_STONE)
    if medicine == "ask":
        return Reply("要吃几瓶理智药？请直接说数量，比如“吃2瓶药刷" + stage + "”。")
    if stone == "ask":
        return Reply("要碎几颗源石？请直接说数量，比如“碎1颗石头刷" + stage + "”。")
    if medicine:
        args["medicine"] = medicine
    if stone:
        args["stone"] = stone
    return Intent("fight", args)


def _has_target(text):
    """Does the sentence name its own stage, 集成战略 or 生息演算?"""
    return bool(ROGUE.search(text) or RECLAIM.search(text) or find_stage(text))


def _follow_up(text, recent):
    """“再来一次”, “再刷5次”, “再打3局”, “换成CE-6”, “改成萨米”: reuse what was started last."""
    if AGAIN.match(text):
        if recent is None:
            return Reply("这次聊天里还没开始过任务，直接说要做什么吧，比如“刷1-7用完理智”。")
        return Intent(recent.tool, dict(recent.args))
    change = CHANGE.match(text)
    if change:
        body = change.group(1)
        if recent is not None and recent.tool in ("rogue", "reclaim") and not find_stage(body):
            said = (_rogue if recent.tool == "rogue" else _reclaim)(body).args
            if said:
                return Intent(recent.tool, dict(recent.args, **said))
        stage = find_stage(body)
        if stage is not None and not FIGHT_VERB.search(body.replace(stage, "")):
            args = {"stage": stage}
            if recent is not None and recent.tool == "fight" and recent.args.get("times"):
                args["times"] = recent.args["times"]
            return Intent("fight", args)
        return None
    if _has_target(text):
        return None
    hours = MORE_HOURS.search(text)
    more = MORE.search(text)
    if not (hours or more):
        return None
    if recent is None:
        return Reply("再做什么？说全一点吧，比如“刷1-7打5次”“打3局萨卡兹”。")
    if hours and recent.tool == "reclaim":
        return Intent("reclaim", dict(recent.args, minutes=cn_number(hours.group(1)) * 60))
    if more and recent.tool == "fight":
        return Intent("fight", {"stage": recent.args["stage"], "times": cn_number(more.group(1))})
    if more and recent.tool == "rogue":
        return Intent("rogue", dict(recent.args, runs=cn_number(more.group(1))))
    return Reply("没明白要再做几次什么，说全一点吧，比如“刷1-7打5次”。")


def _first_match(pairs, text):
    for pattern, value in pairs:
        if pattern.search(text):
            return value
    return None


def _rogue(text):
    """集成战略. Anything not said is left out, so the last choices from the launcher fill it in."""
    args = {}
    lowered = text.lower()
    for word in sorted(ROGUE_THEME_WORDS, key=len, reverse=True):
        if word in lowered:
            args["theme"] = ROGUE_THEME_WORDS[word]
            break
    mode = _first_match(ROGUE_MODE_WORDS, text)
    if mode is not None:
        args["mode"] = mode
    runs = ROGUE_RUNS.search(text)
    if runs:
        args["runs"] = cn_number(runs.group(1))
    return Intent("rogue", args)


def _reclaim(text):
    args = {}
    mode = _first_match(RECLAIM_MODE_WORDS, text)
    if mode is not None:
        args["mode"] = mode
    hours = RECLAIM_HOURS.search(text)
    if hours:
        args["minutes"] = cn_number(hours.group(1)) * 60
    elif "半小时" in text:
        args["minutes"] = 30  # Not offered; the tool check explains the choices.
    return Intent("reclaim", args)
