"""Per-instance daily history."""
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import subprocess
import sys
from xml.etree import ElementTree

from maa_config import CONFIG_FILE, STATE_DIR, VALID_FIGHT_PLANS, load_config, resolve_fight_plan
from mad_progress import read_active_run


CST = timezone(timedelta(hours=8))
STAGES = {"Config": "读取配置", "Maa": "更新 MAA", "Emulator": "启动或连接 MuMu",
          "Game": "更新或打开游戏", "StartUp": "唤醒游戏", "Tasks": "执行日常",
          "Recruit": "公招", "Infrast": "基建", "Fight": "作战", "Mall": "信用商店",
          "Award": "领奖", "Roguelike": "集成战略", "Reclamation": "生息演算", "Visit": "好友访问", "Resources": "核对游戏资源",
          "Shutdown": "关闭模拟器", "Home": "等待游戏首页", "Device": "模拟器连接恢复",
          "Resolution": "调整模拟器分辨率"}


def problem(stage, detail):
    for match, message in (
        ("player index not found", "无法找到所选模拟器"),
        ("TouchModeNotAvailable", "MuMu 触控服务不可用"),
        ("ScreencapFailed", "MAA 无法读取模拟器画面"),
        ("failed to connect to the selected MuMu device", "MAA 未能连接到 MuMu"),
        ("rate limit exceeded", "GitHub 版本查询被限流"),
        ("did not finish booting", "MuMu 启动超时"),
        ("timeout", "等待设备或服务超时"),
    ):
        if match.lower() in detail.lower():
            return message
    return STAGES.get(stage, stage) + "失败，详见当日日志"


def record(state, attempt, text):
    if not attempt.instance.isdecimal():
        return
    folder = state / "runs" / ("mumu-" + attempt.instance) / attempt.day
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "history.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps([datetime.now(CST).isoformat(timespec="seconds"), text], ensure_ascii=False) + "\n")
    except OSError as exc:
        logging.getLogger("maa.daily").warning("Could not save run history: %s", exc)


def read_json(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def day_report(state, instance, day):
    folder = state / "runs" / ("mumu-" + instance) / day
    success = read_json(folder / "success.json")
    tasks = read_json(folder / "tasks.json")
    events = []
    journal = folder / "history.jsonl"
    if journal.is_file():
        for line in journal.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                stamp, text = json.loads(line)
                if isinstance(stamp, str) and isinstance(text, str):
                    events.append((stamp, text))
            except (TypeError, ValueError):
                continue
    finished = success.get("finished_at")
    skipped = success.get("skipped") if isinstance(success.get("skipped"), dict) else {}
    if finished:
        state_text = finished[11:19] + (" ⚠ 已完成日常（作战已跳过）" if skipped else " 已完成日常")
        shutdown = success.get("shutdown_finished_at")
        if shutdown:
            state_text += "，" + shutdown[11:19] + " 已收尾"
        else:
            state_text += "，关停待确认"
    elif events:
        stamp, text = events[-1]
        state_text = stamp[11:19] + " " + text + "（未记录完成）"
    else:
        state_text = "暂无运行记录" if not tasks else "已有任务进度，整轮未完成"
    lines = [s[11:19] + "  " + t for s, t in events]
    done = tasks.get("completed") or success.get("completed")
    if done:
        lines.append("已完成：" + "、".join(STAGES.get(n, n) for n in done))
    for reason in skipped.values():
        if reason and not any(reason in line for line in lines):
            lines.append("⚠ " + str(reason))
    return day + "  " + state_text, lines


def schedule_info(xml, app, now):
    empty = {"registered": False, "enabled": False, "mode": "daily", "time": "", "due": "",
             "wake_to_run": False, "status": ""}
    if isinstance(xml, bytes):
        if xml.startswith((b"\xff\xfe", b"\xfe\xff")):
            xml = xml.decode("utf-16")
        elif b"\x00" in xml[:8]:
            xml = xml.decode("utf-16-le")
        else:
            try:
                xml = xml.decode("utf-8-sig")
            except UnicodeDecodeError:
                xml = xml.decode("oem")
    root = ElementTree.fromstring(xml)
    action = root.find("{*}Actions/{*}Exec")
    if action is None or Path(action.findtext("{*}WorkingDirectory") or "") != app:
        return empty
    wake_to_run = (root.findtext("{*}Settings/{*}WakeToRun") or "").strip().lower() == "true"
    if root.findtext("{*}Settings/{*}Enabled") == "false":
        return {"registered": True, "enabled": False, "mode": "daily", "time": "", "due": "paused",
                "wake_to_run": wake_to_run, "status": "每日计划已暂停"}
    logon_trigger = root.find("{*}Triggers/{*}LogonTrigger")
    cal_trigger = root.find("{*}Triggers/{*}CalendarTrigger")
    if logon_trigger is not None and logon_trigger.findtext("{*}Enabled") != "false":
        fallback_time = ""
        if cal_trigger is not None and cal_trigger.find("{*}ScheduleByDay") is not None and cal_trigger.findtext("{*}Enabled") != "false":
            boundary = cal_trigger.findtext("{*}StartBoundary")
            if boundary:
                try:
                    fallback_time = datetime.fromisoformat(boundary).astimezone().strftime("%H:%M")
                except ValueError:
                    fallback_time = ""
        status = f"开机后自动运行（每日 {fallback_time} 兜底）" if fallback_time else "开机后自动运行"
        return {"registered": True, "enabled": True, "mode": "logon", "time": fallback_time,
                "due": "logon", "wake_to_run": wake_to_run, "status": status}
    trigger = cal_trigger
    if trigger is None or trigger.find("{*}ScheduleByDay") is None:
        return {"registered": True, "enabled": False, "mode": "daily", "time": "", "due": "",
                "wake_to_run": wake_to_run, "status": ""}
    if trigger.findtext("{*}Enabled") == "false":
        return {"registered": True, "enabled": False, "mode": "daily", "time": "", "due": "paused",
                "wake_to_run": wake_to_run, "status": "每日触发器已暂停"}
    start = datetime.fromisoformat(trigger.findtext("{*}StartBoundary")).astimezone()
    now = now.astimezone()
    today = (now.astimezone(CST) - timedelta(hours=4)).date()
    time_str = start.strftime("%H:%M")
    # A 02:00 trigger belongs to the previous CN game day. Local Windows
    # time may also differ from Beijing time.
    for offset in (-1, 0, 1):
        date = now.date() + timedelta(days=offset)
        due = datetime.combine(date, start.time()).astimezone()
        if (due.astimezone(CST) - timedelta(hours=4)).date() == today and due.date() >= start.date():
            upcoming = now < due
            status = ("未到计划时间 " if upcoming else "已过计划时间 ") + due.strftime("%H:%M") + "（本地）"
            return {"registered": True, "enabled": True, "mode": "daily", "time": due.strftime("%H:%M"),
                    "due": "upcoming" if upcoming else "overdue", "wake_to_run": wake_to_run, "status": status}
    return {"registered": True, "enabled": True, "mode": "daily", "time": time_str, "due": "",
            "wake_to_run": wake_to_run, "status": ""}


def schedule_status(xml, app, now):
    return schedule_info(xml, app, now)["status"]


def query_schedule_info(now, app=None):
    empty = {"registered": False, "enabled": False, "time": "", "due": "", "status": ""}
    try:
        result = subprocess.run(["schtasks.exe", "/query", "/tn", r"\MAA-Arknights-Daily", "/xml"],
                                capture_output=True, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode == 0:
            return schedule_info(result.stdout, Path(app) if app else Path(__file__).resolve().parent, now)
    except (OSError, ValueError, TypeError, ElementTree.ParseError, subprocess.TimeoutExpired):
        pass
    return empty


def registered_schedule(instance, now):
    try:
        if load_config().instance != instance:
            return ""
        return query_schedule_info(now)["status"]
    except (OSError, ValueError, TypeError):
        return ""


def is_run_active(state):
    lock_path = Path(state) / "run.lock"
    if not lock_path.is_file():
        return False
    try:
        import msvcrt
        with lock_path.open("r+b") as lock:
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            try:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            return False
    except OSError:
        return False


def fight_results(state, instance, day):
    """One-off fights of a game day, oldest first. They never count as the daily routine."""
    root = Path(state) / "runs" / ("mumu-" + str(instance)) / day / "fights"
    if not root.is_dir():
        return []
    results = []
    # Folders are named HHMMSS and a game day ends at 04:00, so 01:30 comes after 21:05.
    for folder in sorted((p for p in root.iterdir() if p.is_dir()), key=lambda p: (p.name < "04", p.name)):
        result = read_json(folder / "result.json")
        profile = read_json(folder / "profile.json")
        fight = profile.get("Fight") if isinstance(profile.get("Fight"), dict) else {}
        last = ""
        journal = folder / "history.jsonl"
        if journal.is_file():
            lines = journal.read_text(encoding="utf-8", errors="replace").splitlines()
            try:
                last = str(json.loads(lines[-1])[1]) if lines else ""
            except (TypeError, ValueError, IndexError):
                last = ""
        results.append({
            "id": folder.name,
            "kind": ("award" if "Award" in profile else "rogue" if "Roguelike" in profile
                     else "reclaim" if "Reclamation" in profile else "fight"),
            "stage": str(result.get("stage") or fight.get("stage") or ""),
            "times": result.get("times", fight.get("times")),
            "finished_at": str(result.get("finished_at") or ""),
            "skipped": str(result.get("skipped") or ""),
            "last_event": last,
        })
    return results


def day_status(state, instance, day, *, running=False):
    """running: a run is active now, so a day without a result yet has not failed."""
    folder = Path(state) / "runs" / ("mumu-" + instance) / day
    success = read_json(folder / "success.json")
    finished = success.get("finished_at")
    if finished:
        hhmm = finished[11:16] if len(finished) >= 16 else ""
        shut_down = bool(success.get("shutdown_finished_at"))
        skipped = success.get("skipped") if isinstance(success.get("skipped"), dict) else {}
        warning = "；".join(str(v) for v in skipped.values() if v)
        if warning:
            label = f"{day} 完成（作战已跳过，{hhmm}）：{warning}" if hhmm else f"{day} 完成（作战已跳过）：{warning}"
            return {"day": day, "status": "done_partial", "finished_at": hhmm, "label": label,
                    "warning": warning, "failure_stage": "", "failure_kind": "", "shut_down": shut_down}
        return {"day": day, "status": "done", "finished_at": hhmm,
                "label": f"{day} 已完成（{hhmm}）" if hhmm else f"{day} 已完成",
                "warning": "", "failure_stage": "", "failure_kind": "", "shut_down": shut_down}
    failure = read_json(folder / "last_failure.json")
    if failure.get("stage"):
        kind = failure.get("kind") or "failure"
        stage = failure["stage"]
        return {"day": day, "status": "login" if kind == "login" else "failed", "finished_at": "",
                "label": f"{day} {'等待登录' if kind == 'login' else '未完成'}",
                "warning": "", "failure_stage": stage, "failure_kind": kind}
    notif_dir = folder / "notifications"
    if notif_dir.is_dir():
        if (notif_dir / "login.sent").is_file():
            return {"day": day, "status": "login", "finished_at": "", "label": f"{day} 等待登录",
                    "warning": "", "failure_stage": "Login", "failure_kind": "login"}
        failed_markers = sorted(notif_dir.glob("failed-*.sent"))
        if failed_markers:
            stage = failed_markers[-1].stem.removeprefix("failed-")
            return {"day": day, "status": "failed", "finished_at": "", "label": f"{day} 未完成",
                    "warning": "", "failure_stage": stage, "failure_kind": "failure"}
    label, _ = day_report(state, instance, day)
    if "等待登录" in label:
        return {"day": day, "status": "login", "finished_at": "", "label": f"{day} 等待登录",
                "warning": "", "failure_stage": "Login", "failure_kind": "login"}
    if running and "暂无运行记录" not in label:
        return {"day": day, "status": "running", "finished_at": "", "label": f"{day} 正在进行",
                "warning": "", "failure_stage": "", "failure_kind": ""}
    if "暂无运行记录" not in label:
        return {"day": day, "status": "failed", "finished_at": "", "label": f"{day} 未完成",
                "warning": "", "failure_stage": "Tasks", "failure_kind": "failure"}
    return {"day": day, "status": "empty", "finished_at": "", "label": f"{day} 无记录",
            "warning": "", "failure_stage": "", "failure_kind": ""}


def current_fight_settings(config_path=CONFIG_FILE, tasks_path=None):
    tasks_file = Path(tasks_path) if tasks_path else Path(__file__).with_name("daily_tasks.json")
    cfg = read_json(Path(config_path))
    tasks = read_json(tasks_file)
    raw_plan = cfg.get("fight_plan")
    configured = raw_plan.strip().lower() if isinstance(raw_plan, str) and raw_plan.strip().lower() in VALID_FIGHT_PLANS else None
    plan = resolve_fight_plan(configured, tasks)
    use_expiring = cfg.get("use_expiring_medicine") is True
    return plan, use_expiring


def launcher_status(state, instance, now, *, sched=None, running=None, config_path=CONFIG_FILE, tasks_path=None):
    sched = sched if sched is not None else query_schedule_info(now)
    is_running = is_run_active(state) if running is None else bool(running)
    active = read_active_run(state_dir=state) if is_running else None
    fight_plan, use_expiring = current_fight_settings(config_path=config_path, tasks_path=tasks_path)
    today = (now.astimezone(CST) - timedelta(hours=4)).date()
    valid_inst = bool(instance) and bool(re.fullmatch(r"0|[1-9][0-9]*", str(instance)))
    days = []
    summary = ""
    report_text = ""
    if valid_inst:
        inst_str = str(instance)
        # Oldest -> newest (index 0 = 6 days ago, index 6 = today)
        days = [day_status(state, inst_str, (today - timedelta(days=i)).isoformat(), running=is_running and i == 0)
                for i in range(6, -1, -1)]
        rep = report(state, inst_str, now, sched["status"] if sched.get("registered") else "")
        summary = rep["summary"]
        report_text = rep["report"]
    else:
        days = [{"day": (today - timedelta(days=i)).isoformat(), "status": "empty",
                 "finished_at": "", "label": "无记录", "warning": "", "failure_stage": "", "failure_kind": ""}
                for i in range(6, -1, -1)]
    today_info = days[-1]
    today_done = today_info["status"] in ("done", "done_partial")
    needs_attention = (not today_done) and today_info["status"] in ("failed", "login")
    return {
        "running": is_running,
        "active_run": active,
        "scheduled": bool(sched.get("registered")),
        "schedule_enabled": bool(sched.get("registered") and sched.get("enabled")),
        "schedule_mode": sched.get("mode", "daily"),
        "schedule_time": sched.get("time", ""),
        "schedule_due": sched.get("due", ""),
        "wake_to_run": bool(sched.get("wake_to_run", False)),
        "fight_plan": fight_plan,
        "use_expiring_medicine": use_expiring,
        "today_done": today_done,
        "today_shut_down": today_info.get("shut_down", False),
        "today_finished_at": today_info.get("finished_at", ""),
        "today_warning": today_info.get("warning", ""),
        "needs_attention": needs_attention,
        "failure_stage": today_info.get("failure_stage", "") if needs_attention else "",
        "failure_kind": today_info.get("failure_kind", "") if needs_attention else "",
        "days": days,
        "summary": summary,
        "report": report_text,
    }


def report(state, instance, now, schedule=""):
    if not re.fullmatch(r"0|[1-9][0-9]*", instance):
        raise ValueError("模拟器设置无效")
    today = (now.astimezone(CST) - timedelta(hours=4)).date()
    reports = [day_report(state, instance, (today - timedelta(days=i)).isoformat()) for i in range(7)]
    if schedule:
        label, lines = reports[0]
        if "暂无运行记录" in label:
            label = label.replace("暂无运行记录", schedule + "，暂无运行记录")
        reports[0] = label, [schedule, *lines]
    return {"summary": reports[0][0], "report": "\n\n".join("\n".join([label, *lines]) for label, lines in reports)}


if __name__ == "__main__":
    now = datetime.now(CST)
    if len(sys.argv) >= 2 and sys.argv[1] == "--status":
        inst = sys.argv[2] if len(sys.argv) >= 3 else ""
        print(json.dumps(launcher_status(STATE_DIR, inst, now), ensure_ascii=False))
    else:
        print(json.dumps(report(STATE_DIR, sys.argv[1], now, registered_schedule(sys.argv[1], now)), ensure_ascii=False))
