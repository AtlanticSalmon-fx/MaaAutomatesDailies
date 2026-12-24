"""Read-only status for "今天日常做完了吗" built on run_history."""

from datetime import datetime

from maa_config import CONFIG_FILE, CST, STATE_DIR, current_game_day, load_config
import run_history


PLAN_LABELS = {"last": "上次作战", "resource": "按星期刷资源本", "1-7": "1-7", "stage": "固定关卡", "custom": "自定义"}


def collect(state=STATE_DIR, config_path=CONFIG_FILE, now=None):
    """Return a dict for describe(). Never raises: problems become 'error'."""
    now = now or datetime.now(CST)
    try:
        settings = load_config(config_path)
    except ValueError:
        return {"error": "还没有完成设置。请先在 MAD 主界面选好模拟器。"}
    try:
        info = run_history.launcher_status(state, settings.instance, now, config_path=config_path)
    except Exception:  # The chat must still answer when Windows-only checks fail.
        info = {"running": False, "days": [], "scheduled": False, "fight_plan": settings.fight_plan}
    day = current_game_day(now)
    info["fights"] = run_history.fight_results(state, settings.instance, day)
    return info


def describe(info):
    if info.get("error"):
        return info["error"]
    lines = []
    if info.get("running"):
        active = info.get("active_run") or {}
        lines.append("正在运行：" + (active.get("label") or "任务进行中") + "。")
    today = (info.get("days") or [{}])[-1]
    status = today.get("status", "empty")
    if info.get("running") and status in ("login", "failed"):
        status = "running"  # An earlier attempt failed; do not suggest a retry while one is active.
    if status == "done":
        lines.append(f"今天的日常已经清完了（{today.get('finished_at') or '时间未知'}）。")
    elif status == "done_partial":
        lines.append("今天的日常清完了，但作战跳过了：" + (today.get("warning") or "原因未知") + "。")
    elif status == "login":
        lines.append("今天的日常卡在登录，请在 MuMu 里登录游戏后再说“清日常”。")
    elif status == "failed":
        stage = run_history.STAGES.get(today.get("failure_stage"), today.get("failure_stage") or "未知步骤")
        lines.append(f"今天的日常没完成，停在「{stage}」。可以再说一次“清日常”重试。")
    elif not info.get("running"):
        lines.append("今天还没清日常。")
    for fight in info.get("fights") or []:
        kind = fight.get("kind")
        if kind in ("award", "rogue", "reclaim"):
            done = {"award": "领了一次奖励", "rogue": "打了集成战略", "reclaim": "刷了生息演算"}[kind]
            doing = {"award": "领奖励", "rogue": "打集成战略", "reclaim": "刷生息演算"}[kind]
            if fight.get("finished_at"):
                lines.append(f"单独{done}，{fight['finished_at'][11:16]} 完成。")
            elif fight.get("last_event"):
                lines.append(f"单独{doing}：{fight['last_event']}")
            continue
        count = f"{fight['times']} 次" if fight.get("times") else "到理智用完"
        if fight.get("skipped"):
            lines.append(f"单独刷 {fight['stage']}（{count}）没打成：{fight['skipped']}")
        elif fight.get("finished_at"):
            lines.append(f"单独刷了 {fight['stage']}（{count}），{fight['finished_at'][11:16]} 完成。")
        elif fight.get("last_event"):
            lines.append(f"单独刷 {fight['stage']}（{count}）：{fight['last_event']}")
    if info.get("scheduled"):
        state = "已开启" if info.get("schedule_enabled") else "已暂停"
        lines.append(f"定时清日常：{info.get('schedule_time') or '时间未知'}（{state}）。")
    plan = info.get("fight_plan")
    if plan:
        lines.append("日常里的作战：" + PLAN_LABELS.get(plan, plan) + "。")
    lines.append("当前理智暂时读不到。")
    return "\n".join(lines)
