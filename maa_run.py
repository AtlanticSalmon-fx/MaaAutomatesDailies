"""Run the daily profile with the official Python bindings shipped alongside MaaCore."""
import argparse
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET

from game_update import PACKAGE
from maa_config import VALID_FIGHT_PLANS, apply_fight_plan, current_game_day, effective_profile_digest
from mad_progress import emit_progress

TASK_LABELS = {
    "StartUp": "启动游戏",
    "Recruit": "公开招募",
    "Infrast": "基建",
    "Fight": "作战",
    "Mall": "信用商店",
    "Visit": "好友访问",
    "Award": "领取奖励",
    "Roguelike": "集成战略",
    "Reclamation": "生息演算",
}
# Tasks that run for hours: progress shows how long they have been going.
LONG_TASKS = {"Roguelike", "Reclamation"}


PROFILE = Path(__file__).with_name("daily_tasks.json")
BATTLE_PHASE_TASKS = {
    "StartButton2", "BattleStart", "InBattle", "MissionCompleted",
    "FightMissionFailed", "FightMissionFailedAndStop",
    "OfflineConfirmAfterBattle", "ClickCornerAfterPRTS",
}
CONNECTION_ERRORS = {
    "Disconnect", "ConnectFailed", "UnsupportedResolution", "ResolutionError",
    "ResolutionChanged", "ScreencapFailed", "TouchModeNotAvailable",
}


def emit(message):
    print(message, flush=True)


def write_text_synced(path, text):
    """Reach the disk before the rename, so that a power cut cannot leave an empty file."""
    with path.open("w", encoding="utf-8") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())


def save_completed(path, identity, completed, queue_complete=False, skipped=None, items_used=False):
    if path:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        payload = {"identity": identity, "completed": sorted(completed),
                   "queue_complete": queue_complete}
        if skipped:
            payload["skipped"] = dict(skipped)
        if items_used:
            payload["items_used"] = True
        write_text_synced(tmp, json.dumps(payload, ensure_ascii=False))
        os.replace(tmp, path)


def hard_timeout():
    # A synchronous native connect, stop or destructor can also hang.
    try:
        emit("MAA timeout. This run has been stopped.")
    finally:
        os._exit(124)


class ParentStopped(RuntimeError):
    pass


class LoginRequired(RuntimeError):
    pass


class DeviceConnectionError(RuntimeError):
    pass


def screen_available(adb, serial):
    # Count on Android so the probe transfers no screenshots to disk or the PC.
    try:
        result = subprocess.run([str(adb), "-s", serial, "shell", "screencap | wc -c"],
                                capture_output=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
        return result.returncode == 0 and int(result.stdout.strip()) > 1024
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return False


def shows_login_prompt(raw):
    # uiautomator appends a status line after the XML. Only inspect the game
    # in the active window, never an input method or another app's controls.
    if len(raw) > 2_000_000:
        return False
    start = raw.find(b"<hierarchy")
    end = raw.find(b"</hierarchy>")
    if start < 0 or end < start:
        return False
    try:
        window = ET.fromstring(raw[start:end + len(b"</hierarchy>")]).find("node")
    except (ET.ParseError, ValueError):
        return False
    if window is None or window.get("package") != PACKAGE:
        return False

    labels = set()
    has_input = has_password = False
    pending = [window]
    while pending:
        node = pending.pop()
        if node.get("package") != PACKAGE or node.get("visible-to-user") == "false":
            continue
        pending.extend(node)
        if node.get("class") == "android.widget.EditText" and node.get("enabled") != "false":
            has_input = True
            has_password |= node.get("password") == "true"
        if node.get("password") != "true":
            labels.update(node.get(key, "").strip() for key in ("text", "content-desc"))

    # A login form may still be visible underneath a maintenance/network notice.
    unavailable = r"维护|网络(?:连接)?(?:异常|错误|失败|超时|中断|不可用)|无法连接(?:到)?服务器|连接(?:已)?(?:丢失|断开|中断)"
    if any(re.search(unavailable, label) for label in labels):
        return False
    expired = r"(?:您的|当前)?(?:(?:账号|帐号|账户)的?)?(?:登录(?:状态|凭证|信息)?|会话)(?:已经|已)?(?:失效|过期)"
    if any(re.fullmatch(expired + r"(?:[，,。！!\s]*请(?:您)?重新登录)?[。！!]?", label) for label in labels):
        return True
    login = labels & {"登录", "账号登录", "密码登录", "验证码登录", "手机验证码登录", "手机号登录"}
    code = labels & {"获取验证码", "发送验证码", "请输入验证码", "请输入短信验证码", "请输入手机验证码"}
    verification = labels & {"新设备验证", "登录验证", "账号安全验证"}
    return bool(has_input and ((login and (code or has_password)) or (verification and code)))


def needs_official_login(adb, serial):
    # Piping the dump gives the Android FileWriter a writable stdout without
    # creating an XML file on the device. Never forward raw UI data to a log.
    try:
        result = subprocess.run([str(adb), "-s", serial, "exec-out", "sh", "-c",
                                 "uiautomator dump /proc/self/fd/1 | cat"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and shows_login_prompt(result.stdout)


def monitor_parent(pid):
    """Hold the original Windows process object, not just its recyclable PID."""
    import _winapi
    import ctypes
    from ctypes import wintypes

    if pid <= 0 or pid != os.getppid():
        raise ParentStopped("Daily runner is no longer the child of its scheduler")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    get_times = kernel.GetProcessTimes
    get_times.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    get_times.restype = wintypes.BOOL

    def creation_time(handle):
        times = [wintypes.FILETIME() for _ in range(4)]
        if not get_times(handle, *(ctypes.byref(stamp) for stamp in times)):
            raise ctypes.WinError(ctypes.get_last_error())
        return (times[0].dwHighDateTime << 32) | times[0].dwLowDateTime

    # PROCESS_QUERY_LIMITED_INFORMATION is required by GetProcessTimes.
    try:
        handle = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 0x1000, False, pid)
    except OSError as exc:
        raise ParentStopped("Cannot attach to the scheduler process") from exc
    lost = threading.Event()

    def wait():
        try:
            _winapi.WaitForSingleObject(handle, _winapi.INFINITE)
        finally:
            lost.set()
            _winapi.CloseHandle(handle)
            # Allow the task loop to stop MaaCore gracefully first. This also bounds
            # cancellation while the DLL is stuck inside connect, stop or teardown.
            time.sleep(2)
            os._exit(125)

    try:
        if (_winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_TIMEOUT or
                creation_time(handle) > creation_time(_winapi.GetCurrentProcess())):
            raise ParentStopped("Scheduler exited before the daily runner initialized")
        threading.Thread(target=wait, name="scheduler-monitor", daemon=True).start()
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    return lost


def check_parent(lost):
    if lost is not None and lost.is_set():
        raise ParentStopped("Scheduler stopped; cancelling MaaCore")


def fight_stop_reason(code, info):
    # These paths terminate the Fight ProcessTask with MAA's successful Stop action.
    # The normal insufficient-sanity exit and transient recognition retries are valid.
    if info.get("taskchain") != "Fight" or info.get("subtask") != "ProcessTask":
        return None
    details = info.get("details")
    if not isinstance(details, dict) or not isinstance(details.get("task"), str):
        return None
    task = details["task"].rsplit("@", 1)[-1]
    if code == 20001:
        if task == "FightMissionFailedAndStop":
            return "auto-deploy repeatedly failed"
        if task == "OfflineConfirmAfterBattle":
            return "game went offline in battle"
    if code == 20003 and info.get("what") == "ExceededLimit":
        if task == "FightMissionFailed":
            return "auto-deploy repeatedly failed"
        if task in {"ClickCornerAfterPRTS", "ClickCorner"}:
            return "could not recognize the battle result or return to the stage"
    return None


def fight_skip_reason(tasks, fallback_stages=()):
    stage = ""
    if isinstance(tasks, dict) and isinstance(tasks.get("Fight"), dict):
        stage = str(tasks["Fight"].get("stage") or "").strip()
    primary = stage or "上次作战"
    tried = [primary]
    for fb in fallback_stages or ():
        fb_str = str(fb).strip()
        if fb_str and fb_str not in tried:
            tried.append(fb_str)
    if len(tried) == 1:
        label = tried[0]
    elif len(tried) == 2:
        label = f"{tried[0]}及 {tried[1]}"
    else:
        label = "、".join(tried[:-1]) + " 及 " + tried[-1]
    return f"{label} 尚未解锁或还不能代理指挥，今天跳过了作战"


def is_battle_phase_event(code, info):
    if code not in (20001, 20003) or info.get("taskchain") != "Fight":
        return False
    details = info.get("details")
    if not isinstance(details, dict) or not isinstance(details.get("task"), str):
        return False
    task = details["task"].rsplit("@", 1)[-1]
    return task in BATTLE_PHASE_TASKS


def is_skippable_fight_failure(code, *, entered_battle=False, why=None):
    # Only skip when Fight fails with TaskChainError (10000) before any battle starts
    # (e.g., stage not unlocked or PRTS auto-deploy unavailable).
    if why is not None or entered_battle:
        return False
    return code == 10000


def run(args, parent_lost=None):
    check_parent(parent_lost)
    folder = args.maa_dir.resolve(strict=True)
    profile_bytes = args.tasks.read_bytes()
    raw_tasks = json.loads(profile_bytes.decode("utf-8-sig"))
    if not raw_tasks or next(iter(raw_tasks)) != "StartUp" or not all(
            isinstance(value, dict) for value in raw_tasks.values()):
        raise ValueError("The profile must start with StartUp and contain task parameter objects")
    fight_plan = getattr(args, "fight_plan", None)
    use_expiring = bool(getattr(args, "use_expiring_medicine", False))
    day = getattr(args, "game_day", None) or current_game_day()
    options = getattr(args, "daily_options", None)
    tasks, _active_plan, fallback_stages, modified = apply_fight_plan(
        raw_tasks, configured_plan=fight_plan, use_expiring_medicine=use_expiring, day=day,
        daily_options=json.loads(options) if options else None,
    )
    profile_digest = effective_profile_digest(profile_bytes, tasks, fallback_stages, modified=modified)
    if getattr(args, "expected_profile_sha256", None) and profile_digest != args.expected_profile_sha256:
        raise ValueError("Daily profile changed after the login reminder was issued.")
    tasks["StartUp"].update(client_type=args.client_type, start_game_enabled=True)
    if "Fight" in tasks:
        tasks["Fight"]["client_type"] = args.client_type
    identity = [args.serial, args.client_type, profile_digest]
    completed = set()
    skipped = {}
    queue_complete = False
    # Set once a fight that may spend potions or Originite Prime has started today.
    items_used = False

    def save(queue_complete=False):
        save_completed(args.checkpoint, identity, completed, queue_complete=queue_complete, skipped=skipped,
                       items_used=items_used)

    previous = None
    if not args.check and args.checkpoint and args.checkpoint.exists():
        try:
            previous = json.loads(args.checkpoint.read_text(encoding="utf-8"))
            if not isinstance(previous, dict):
                raise ValueError("not an object")
        except ValueError as exc:
            # Half-written by a power cut. Doing the tasks again is harmless; spending twice is not.
            emit(f"WARNING Unreadable progress file, starting over without sanity items: {exc}")
            previous, items_used = None, True
    if previous is not None:
        items_used = previous.get("items_used") is True
        prev_identity = previous.get("identity")
        if not isinstance(prev_identity, list) or prev_identity[:2] != identity[:2]:
            raise ValueError("Checkpoint device or profile differs. Use a separate checkpoint.")
        completed.update(previous.get("completed", []))
        if isinstance(previous.get("skipped"), dict):
            skipped.update(previous["skipped"])
        queue_complete = previous.get("queue_complete") is True
        if prev_identity != identity:
            if "Fight" in skipped:
                skipped.pop("Fight", None)
                queue_complete = False
            save(queue_complete)
    fight = tasks.get("Fight", {})
    if items_used and (fight.get("medicine") or fight.get("stone")):
        emit("An earlier attempt may already have used the chosen sanity items; continuing without them.")
        fight.update(medicine=0, stone=0)
    pending = {name: value for name, value in tasks.items()
               if name == "StartUp" or (name not in completed and name not in skipped)}
    if queue_complete and set(tasks).issubset(completed | set(skipped)):
        emit("All daily tasks are already complete for this checkpoint.")
        return

    # Follow the version of the bindings that belongs to the loaded DLL.
    sys.path.insert(0, str(folder / "Python"))
    os.chdir(folder)
    from asst.asst import Asst
    from asst.utils import InstanceOptionType

    args.core_log_dir.mkdir(parents=True, exist_ok=True)
    incremental = folder / "cache"
    if not (incremental / "resource").is_dir():
        incremental = None
    if not Asst.load(path=folder, incremental_path=incremental, user_dir=args.core_log_dir):
        raise RuntimeError("MaaCore could not load its resources")
    events = Queue()

    @Asst.CallBackType
    def on_message(code, raw, _):
        if code not in {0, 1, 2, 3, 10000, 10001, 10002, 10004, 20000, 20001, 20003}:
            return
        try:
            info = (json.loads(raw) if raw else {}) or {}
            if not isinstance(info, dict):
                raise ValueError("Invalid callback payload")
            if code in (20001, 20003):
                if is_battle_phase_event(code, info):
                    events.put((20001, {"taskchain": "Fight", "entered_battle": True}))
                reason = fight_stop_reason(code, info)
                if reason:
                    events.put((code, {"taskchain": "Fight", "why": reason}))
                return
            if code != 2 or info.get("what") in CONNECTION_ERRORS:
                events.put((code, info))
        except (ValueError, AttributeError, TypeError):
            events.put((0, {"what": "Invalid native callback"}))

    core = Asst(callback=on_message)
    success = False
    started = False
    try:
        if not core.set_instance_option(InstanceOptionType.touch_type, args.touch_mode):
            raise RuntimeError("MaaCore rejected the configured touch mode")
        check_parent(parent_lost)
        if not args.check and not core.connect(str(args.adb), args.serial, "MuMuEmulator12"):
            raise DeviceConnectionError("MaaCore failed to connect to the selected MuMu device")
        ids = {}
        for name, params in pending.items():
            task_id = core.append_task(name, params)
            if not task_id:
                raise ValueError(f"MaaCore rejected the {name} task")
            ids[task_id] = name
        if args.check:
            emit("Profile accepted by MaaCore: " + ", ".join(ids.values()))
            return
        check_parent(parent_lost)
        if not core.start():
            raise RuntimeError("MaaCore failed to start the daily queue")
        started = True
        idle_since = None
        failed = set()
        hard_failed = set()
        fight_entered_battle = False
        fight_needs_fallback = False
        finished_this_run = set()
        next_probe = time.monotonic() + 150
        missed_probes = 0
        task_order = {task_name: idx for idx, task_name in enumerate(pending, start=1)}
        task_count = len(pending)
        active_label = "准备执行日常"
        active_index = 0
        last_progress = time.monotonic()
        long_started = None
        time_limit = getattr(args, "time_limit_minutes", None)
        stop_at = time.monotonic() + time_limit * 60 if time_limit else None

        def progress_label():
            if long_started is None:
                return f"正在做：{active_label}"
            return f"正在做：{active_label} · 已跑 {int((time.monotonic() - long_started) // 60)} 分钟"

        def run_fallback_stage(fb_stage):
            nonlocal started, next_probe, missed_probes, last_progress
            fb_fight = dict(tasks["Fight"])
            fb_fight["stage"] = fb_stage
            fb_fight["stone"] = 0
            fb_fight["medicine"] = 0
            fb_fight["medicine_expire_days"] = 2 if use_expiring else 0
            fb_fight.pop("expiring_medicine", None)
            fb_ids = {}
            for fb_name, fb_params in (("StartUp", tasks["StartUp"]), ("Fight", fb_fight)):
                tid = core.append_task(fb_name, fb_params)
                if not tid:
                    raise ValueError(f"MaaCore rejected the fallback {fb_name} task")
                fb_ids[tid] = fb_name
            check_parent(parent_lost)
            emit(f"FALLBACK Fight: trying {fb_stage}")
            emit_progress("daily", f"正在回退作战：{fb_stage}", persist=True)
            if not core.start():
                raise RuntimeError("MaaCore failed to start the fallback fight queue")
            started = True
            fb_idle_since = None
            fb_entered_battle = False
            fb_hard_failed = False
            fb_failed = False
            fb_skippable = False
            fb_done = False
            while True:
                check_parent(parent_lost)
                now_m = time.monotonic()
                if now_m >= next_probe:
                    missed_probes = 0 if screen_available(args.adb, args.serial) else missed_probes + 1
                    if missed_probes >= 3:
                        raise DeviceConnectionError("MaaCore error: ScreencapFailed (three failed device probes)")
                    next_probe = now_m + (20 if missed_probes else 150)
                if now_m - last_progress >= 8:
                    emit_progress("daily", f"正在回退作战：{fb_stage}", persist=True)
                    last_progress = now_m
                try:
                    fb_code, fb_info = events.get(timeout=0.25)
                except Empty:
                    if core.running():
                        fb_idle_since = None
                    elif fb_idle_since is None:
                        fb_idle_since = time.monotonic()
                    elif time.monotonic() - fb_idle_since > 10:
                        raise RuntimeError("MaaCore stopped without reporting fallback queue completion")
                    continue
                fb_name = fb_ids.get(fb_info.get("taskid"), fb_info.get("taskchain", "unknown"))
                if fb_code in (0, 1, 2):
                    if fb_code == 2 and fb_info.get("what") in {"Disconnect", "ConnectFailed", "ScreencapFailed", "TouchModeNotAvailable"}:
                        raise DeviceConnectionError(f"MaaCore error: {fb_info['what']}")
                    raise RuntimeError(f"MaaCore error: {fb_info.get('what') or fb_code}")
                if fb_code == 10001:
                    next_probe = time.monotonic() + 150
                    missed_probes = 0
                elif fb_code == 10002 and fb_name == "Fight":
                    if not fb_failed and not fb_skippable:
                        fb_done = True
                elif fb_code in (10000, 10004):
                    if fb_name == "Fight" and not fb_hard_failed and is_skippable_fight_failure(
                        fb_code, entered_battle=fb_entered_battle
                    ):
                        fb_skippable = True
                        continue
                    fb_failed = True
                    emit(f"FAILED {fb_name}")
                    if fb_name == "StartUp":
                        details = fb_info.get("details", {})
                        if (fb_code == 10000 and args.client_type == "Official" and isinstance(details, dict)
                                and not details.get("error") and core.stop()):
                            started = False
                            check_parent(parent_lost)
                            if needs_official_login(args.adb, args.serial):
                                raise LoginRequired("官服客户端要求登录或验证账号。请在 MuMu 中完成后进入游戏首页，再继续日常。")
                        raise RuntimeError("未能进入游戏首页。请检查是否需要登录、服务器是否维护，或游戏资源是否仍在下载。")
                elif fb_code == 20000:
                    steps = ", ".join(str(step) for step in (fb_info.get("first") or []))
                    emit(f"WARNING {fb_name}: {fb_info.get('what') or steps or fb_info.get('subtask') or 'subtask error'}")
                elif fb_code in (20001, 20003):
                    if fb_info.get("entered_battle"):
                        fb_entered_battle = True
                        continue
                    if not fb_failed and fb_info.get("why"):
                        fb_hard_failed = True
                        fb_failed = True
                        emit(f"FAILED Fight: {fb_info['why']}")
                elif fb_code == 3:
                    started = False
                    if fb_failed:
                        raise RuntimeError("Daily tasks incomplete: Fight")
                    if fb_done:
                        return "done"
                    if fb_skippable:
                        return "skipped"
                    raise RuntimeError("Daily tasks incomplete: Fight")

        while True:
            check_parent(parent_lost)
            now_mono = time.monotonic()
            if now_mono >= next_probe:
                missed_probes = 0 if screen_available(args.adb, args.serial) else missed_probes + 1
                if missed_probes >= 3:
                    raise DeviceConnectionError("MaaCore error: ScreencapFailed (three failed device probes)")
                next_probe = now_mono + (20 if missed_probes else 150)
            if stop_at is not None and now_mono >= stop_at:
                # The player asked for this much time: stopping here is a normal finish.
                emit("TIME LIMIT reached, stopping MaaCore")
                core.stop()
                started = False
                completed.update(pending)
                save(queue_complete=True)
                success = True
                emit("COMPLETE " + ", ".join(tasks) + " (time limit)")
                return
            if active_index > 0 and now_mono - last_progress >= 8:
                emit_progress("daily", progress_label(), index=active_index, count=task_count, persist=True)
                last_progress = now_mono
            try:
                code, info = events.get(timeout=0.25)
            except Empty:
                if core.running():
                    idle_since = None
                elif idle_since is None:
                    idle_since = time.monotonic()
                elif time.monotonic() - idle_since > 10:
                    raise RuntimeError("MaaCore stopped without reporting queue completion")
                continue
            name = ids.get(info.get("taskid"), info.get("taskchain", "unknown"))
            if code in (0, 1, 2):
                if code == 2 and info.get("what") in {"Disconnect", "ConnectFailed", "ScreencapFailed", "TouchModeNotAvailable"}:
                    raise DeviceConnectionError(f"MaaCore error: {info['what']}")
                raise RuntimeError(f"MaaCore error: {info.get('what') or code}")
            if code == 10001:
                emit(f"START {name}")
                if name == "Fight" and not items_used and (fight.get("medicine") or fight.get("stone")):
                    items_used = True
                    save()
                active_label = TASK_LABELS.get(name, name)
                active_index = task_order.get(name, active_index + 1)
                long_started = time.monotonic() if name in LONG_TASKS else None
                emit_progress("daily", progress_label(), index=active_index, count=task_count, persist=True)
                last_progress = time.monotonic()
                next_probe = time.monotonic() + 150
                missed_probes = 0
            elif code == 10002 and name in pending:
                if name in failed or name in skipped or (name == "Fight" and fight_needs_fallback):
                    continue
                completed.add(name)
                finished_this_run.add(name)
                save()
                emit(f"DONE {name}")
            elif code in (10000, 10004):
                if name == "Fight" and name not in hard_failed and is_skippable_fight_failure(
                    code, entered_battle=fight_entered_battle
                ):
                    if fallback_stages:
                        fight_needs_fallback = True
                        finished_this_run.add("Fight")
                        emit(f"WARNING Fight: primary stage unavailable, queued fallback ({', '.join(fallback_stages)})")
                        continue
                    reason_text = fight_skip_reason(tasks)
                    skipped["Fight"] = reason_text
                    finished_this_run.add("Fight")
                    save()
                    emit(f"SKIPPED Fight: {reason_text}")
                    continue
                failed.add(name)
                emit(f"FAILED {name}")
                if name == "StartUp":
                    # Stop following tasks before inspecting the screen that blocked StartUp.
                    details = info.get("details", {})
                    if (code == 10000 and args.client_type == "Official" and isinstance(details, dict)
                            and not details.get("error") and core.stop()):
                        started = False
                        check_parent(parent_lost)
                        if needs_official_login(args.adb, args.serial):
                            raise LoginRequired("官服客户端要求登录或验证账号。请在 MuMu 中完成后进入游戏首页，再继续日常。")
                    raise RuntimeError("未能进入游戏首页。请检查是否需要登录、服务器是否维护，或游戏资源是否仍在下载。")
            elif code == 20000:
                steps = ", ".join(str(step) for step in (info.get("first") or []))
                emit(f"WARNING {name}: {info.get('what') or steps or info.get('subtask') or 'subtask error'}")
            elif code in (20001, 20003):
                if info.get("entered_battle"):
                    fight_entered_battle = True
                    continue
                if name not in failed and info.get("why"):
                    hard_failed.add(name)
                    failed.add(name)
                    skipped.pop(name, None)
                    emit(f"FAILED {name}: {info['why']}")
            elif code == 3:
                started = False
                missing = (set(pending) - finished_this_run) | failed
                if missing:
                    raise RuntimeError("Daily tasks incomplete: " + ", ".join(sorted(missing)))
                if fight_needs_fallback and fallback_stages:
                    fb_succeeded = False
                    for fb_stage in fallback_stages:
                        outcome = run_fallback_stage(fb_stage)
                        if outcome == "done":
                            completed.add("Fight")
                            skipped.pop("Fight", None)
                            save()
                            emit("DONE Fight")
                            emit(f"FALLBACK Fight succeeded on {fb_stage}")
                            fb_succeeded = True
                            break
                    if not fb_succeeded:
                        reason_text = fight_skip_reason(tasks, fallback_stages)
                        skipped["Fight"] = reason_text
                        save()
                        emit(f"SKIPPED Fight: {reason_text}")
                save(queue_complete=True)
                success = True
                emit("COMPLETE " + ", ".join(tasks))
                return
    except DeviceConnectionError:
        # A frozen native controller can also hang in stop/destruction. The
        # enclosing process may recover only after this worker has fully exited.
        timer = threading.Timer(25, os._exit, args=(4,))
        timer.daemon = True
        timer.start()
        raise
    finally:
        if started and not success:
            core.stop()
        del core


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--maa-dir", required=True, type=Path)
    parser.add_argument("--adb", type=Path)
    parser.add_argument("--serial", default="")
    parser.add_argument("--tasks", type=Path, default=PROFILE)
    parser.add_argument("--fight-plan", choices=list(VALID_FIGHT_PLANS), default=None)
    parser.add_argument("--use-expiring-medicine", action="store_true")
    parser.add_argument("--daily-options", help="JSON of the launcher's 日常 page choices")
    parser.add_argument("--game-day", default=None)
    parser.add_argument("--expected-profile-sha256", help=argparse.SUPPRESS)
    parser.add_argument("--client-type", choices=["Official", "Bilibili"], default="Official")
    parser.add_argument("--touch-mode", choices=["minitouch", "adb"], default="minitouch")
    parser.add_argument("--checkpoint", type=Path, help="Per-game-day progress file for this device")
    parser.add_argument("--core-log-dir", type=Path,
                        default=Path(os.getenv("LOCALAPPDATA", ".")) / "MAA-Daily" / "core")
    parser.add_argument("--timeout-minutes", type=float, default=180)
    parser.add_argument("--time-limit-minutes", type=float,
                        help="Stop MaaCore after this long and count the run as finished")
    parser.add_argument("--parent-pid", type=int, help="Stop when this Windows parent process exits")
    parser.add_argument("--check", action="store_true", help="Load MaaCore and validate tasks without connecting")
    args = parser.parse_args()
    if not args.check and (not args.adb or not args.adb.is_file() or not args.serial):
        parser.error("--adb must exist and --serial must identify the MuMu instance")
    if not 0 < args.timeout_minutes <= 1440:
        parser.error("--timeout-minutes must be between 0 and 1440")
    if args.time_limit_minutes is not None and not 0 < args.time_limit_minutes < args.timeout_minutes:
        parser.error("--time-limit-minutes must be positive and below --timeout-minutes")
    for key in ("adb", "checkpoint", "core_log_dir", "tasks"):
        if getattr(args, key) is not None:
            setattr(args, key, getattr(args, key).resolve())
    parent_lost = monitor_parent(args.parent_pid) if args.parent_pid is not None else None
    watchdog = threading.Timer(args.timeout_minutes * 60, hard_timeout)
    watchdog.daemon = True
    watchdog.start()
    try:
        run(args, parent_lost)
    finally:
        watchdog.cancel()


if __name__ == "__main__":
    try:
        main()
    except ParentStopped:
        sys.exit(125)
    except LoginRequired as exc:
        print(exc, file=sys.stderr, flush=True)
        sys.exit(3)
    except DeviceConnectionError as exc:
        print(f"MAA daily failed: {exc}", file=sys.stderr, flush=True)
        sys.exit(4)
    except (OSError, ValueError, KeyError, ImportError, RuntimeError) as exc:
        print(f"MAA daily failed: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)
