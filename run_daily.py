"""Update MAA and Arknights and run one daily routine on this Windows computer."""

import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parent


def open_install_marker():
    executable = Path(sys.executable)
    if (os.name != "nt" or ROOT.name.lower() != "app"
            or executable.parent != ROOT.parent / "runtime"
            or executable.name.lower() not in {"python.exe", "pythonw.exe"}):
        return None
    try:
        return (ROOT.parent / ".installed").open("rb")
    except FileNotFoundError:
        return None  # Portable ZIP.


if __name__ == "__main__":
    # The scheduler launches pythonw directly. Exit quickly if an installer is
    # replacing its files, before importing app modules or starting any work.
    try:
        install_marker = open_install_marker()
    except OSError as exc:
        if sys.stderr is not None:
            print(f"安装目录暂不可用，请稍后再试。{exc}", file=sys.stderr)
        sys.exit(1)

import argparse
import contextlib
import dataclasses
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import logging
import re
import subprocess
import time

from game_update import PACKAGE, ResourceDownloadInProgress, adb_command, ensure_game, verify_resources
from daily_notifications import DailyAttempt, clear_resolved, notification_folder, notify_once
from login_ticket import issue_ticket, valid_ticket
from maa_config import (STAGE_PATTERN, STATE_DIR, Settings, apply_fight_plan, effective_profile_digest, load_config,
                        parse_daily_options)
from maa_run import DeviceConnectionError, needs_official_login, write_text_synced
from mad_progress import PREFIX as MAD_PREFIX, clear_active_run, emit_error, emit_event, emit_progress, emit_setup_row, gui_enabled
from run_history import STAGES, problem, read_json, record
from maa_update import core_version, ensure_idle


STATE = STATE_DIR
CST = timezone(timedelta(hours=8))
LOG = logging.getLogger("maa.daily")
LOGIN_WAIT_SECONDS = 30 * 60
# Task Scheduler only restarts a task that could not be launched, not one that exits with an error.
SCHEDULED_RETRIES = 2
SCHEDULED_RETRY_SECONDS = 15 * 60


def game_day():
    return (datetime.now(CST) - timedelta(hours=4)).date().isoformat()


# Exit code for "another run holds the lock". Not 2: argparse and early startup errors exit 2.
EXIT_ALREADY_RUNNING = 75
# A one-off fight that could not be entered: the stage is closed, locked or has no auto deploy.
EXIT_NOT_FOUGHT = 76


class AlreadyRunning(Exception):
    pass


class LoginRequired(Exception):
    pass


class InactiveLoginReminder(Exception):
    pass


@contextlib.contextmanager
def file_lock(path, wait_while=None):
    import msvcrt

    # Windows releases this file lock even if the process exits unexpectedly.
    with path.open("a+b") as lock:
        lock.seek(0)
        while True:
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError as exc:
                if wait_while is None or not wait_while():
                    raise AlreadyRunning("Another MAA daily run is already active.") from exc
                time.sleep(1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


def single_run():
    # The window's status check holds this lock for an instant every few seconds.
    deadline = time.monotonic() + 3
    return file_lock(STATE / "run.lock", wait_while=lambda: time.monotonic() < deadline)


class CommandError(RuntimeError):
    def __init__(self, name, code, message):
        super().__init__(f"{name} exited {code}: {message}")
        self.response = message


class DeviceBootTimeout(RuntimeError):
    pass


class ResolutionMismatchError(RuntimeError):
    pass


def output(command, timeout=30):
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8",
                            errors="replace", timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        message = (result.stderr or result.stdout).strip()[-1000:]
        raise CommandError(Path(command[0]).name, result.returncode, message)
    return result.stdout.strip()


def mumu_command(mumu_dir, *arguments):
    response = json.loads(output([mumu_dir / "mumu-cli.exe", *arguments], timeout=90))
    if response.get("errcode") or response.get("error_code"):
        raise CommandError("mumu-cli.exe", response.get("errcode") or response["error_code"], json.dumps(response))
    return response


def start_emulator(settings=None, *, restart=False):
    settings = settings or load_config()
    instance = settings.instance

    def info():
        result = mumu_command(settings.mumu_dir, "info", "-v", instance)
        if str(result.get("index")) != instance:
            raise RuntimeError(f"MuMu instance {instance} was not found.")
        if result.get("launch_err_code"):
            raise RuntimeError(f"MuMu failed to start: {result.get('launch_err_msg')}")
        return result

    device = info()
    if restart and device.get("is_process_started"):
        mumu_command(settings.mumu_dir, "control", "-v", instance, "restart")
    elif not device.get("is_process_started"):
        LOG.info("Starting MuMu instance %s.", instance)
        mumu_command(settings.mumu_dir, "control", "-v", instance, "launch")
    adb = settings.mumu_dir / "adb.exe"
    deadline = time.monotonic() + 300
    last_error = "waiting for Android"
    last_beat = time.monotonic()
    emit_progress("mumu", "正在启动模拟器", state_dir=STATE, persist=True)
    while time.monotonic() < deadline:
        if time.monotonic() - last_beat >= 5:
            emit_progress("mumu", "正在等待模拟器启动完成", state_dir=STATE, persist=True)
            last_beat = time.monotonic()
        try:
            device = info()
        except CommandError as exc:
            # The launcher has already confirmed this exact index. While its
            # RPC service starts it can temporarily lose the registered player.
            try:
                error = json.loads(exc.response)
            except ValueError:
                raise exc
            if not isinstance(error, dict) or -200 not in (error.get("errcode"), error.get("error_code")):
                raise
            last_error = "MuMu is still registering this instance"
            time.sleep(3)
            continue
        except subprocess.TimeoutExpired:
            last_error = "MuMu did not respond to the instance query"
            continue
        if device.get("is_android_started") and device.get("adb_port"):
            host = str(device.get("adb_host_ip", "127.0.0.1"))
            if not ipaddress.ip_address(host).is_loopback:
                raise RuntimeError(f"Expected local MuMu ADB address, got {host}.")
            serial = f"{host}:{int(device['adb_port'])}"
            try:
                output([adb, "connect", serial], timeout=15)
                if output([adb, "-s", serial, "shell", "getprop", "sys.boot_completed"], timeout=15) == "1":
                    LOG.info("MuMu instance %s is ready at %s.", instance, serial)
                    return adb, serial
            except (RuntimeError, subprocess.TimeoutExpired) as exc:
                last_error = str(exc)
        time.sleep(3)
    raise DeviceBootTimeout(f"MuMu did not finish booting within five minutes ({last_error}).")


def run_module(script, arguments, attempt=None, *, note=None):
    if note is None:
        def note(text):
            record(STATE, attempt, text)
    python = Path(sys.executable).with_name("python.exe")
    command = [python, "-B", "-u", "-X", "utf8", ROOT / script, *arguments]
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          encoding="utf-8", errors="replace", env=env, cwd=ROOT,
                          creationflags=subprocess.CREATE_NO_WINDOW) as runner:
        failed_task = None
        active_task = None
        for line in runner.stdout:
            message = line.rstrip()
            if message.startswith(MAD_PREFIX):
                if gui_enabled() and sys.stderr is not None:
                    print(message, file=sys.stderr, flush=True)
                continue
            LOG.info("%s", message)
            if attempt is not None and (message.startswith("MAA daily failed:") or "rate limit exceeded" in message.lower()):
                attempt.diagnostic = message
            if attempt is not None and script == "maa_run.py":
                match = re.fullmatch(r"(START|DONE|FAILED|SKIPPED) (StartUp|Fight|Recruit|Infrast|Mall|Visit|Award|Roguelike|Reclamation)(?:: (.*))?", message)
                if match:
                    event, task, detail = match.groups()
                    if event == "START":
                        active_task = task
                        note("开始" + STAGES[task])
                    elif event == "SKIPPED":
                        note(detail or ("跳过了" + STAGES[task]))
                        if task == active_task:
                            active_task = None
                    elif event == "FAILED" and failed_task is None:
                        failed_task = task
                    elif event == "DONE" and task == active_task:
                        active_task = None
        if runner.wait():
            if script == "maa_run.py" and runner.returncode == 3:
                raise LoginRequired("明日方舟需要登录。请在 MuMu 中登录或验证账号，进入游戏首页后继续。")
            if attempt is not None:
                attempt.stage = failed_task or active_task or attempt.stage
            if script == "maa_run.py" and runner.returncode == 4:
                raise DeviceConnectionError("MAA 与 MuMu 的截图、触控或连接中断。")
            raise RuntimeError(f"{script} exited {runner.returncode}. See the output above.")


def bring_game_to_front(adb, serial):
    launcher = adb_command(adb, serial, "shell", "cmd", "package", "resolve-activity", "--brief",
                           "-a", "android.intent.action.MAIN", "-c", "android.intent.category.LAUNCHER", PACKAGE)
    activity = launcher.strip().splitlines()[-1]
    if not re.fullmatch(re.escape(PACKAGE) + r"/[\w.$]+", activity):
        raise RuntimeError(f"Could not resolve the Arknights Android launcher: {activity}")
    foreground = adb_command(adb, serial, "shell", "dumpsys", "activity", "activities")
    if not re.search(r"topResumedActivity=[^\n]*" + re.escape(PACKAGE) + "/", foreground):
        reply = adb_command(adb, serial, "shell", "am", "start", "-a", "android.intent.action.MAIN",
                            "-c", "android.intent.category.LAUNCHER", "-n", activity)
        if "Error" in reply or "Exception" in reply:
            raise RuntimeError(f"Android could not open Arknights: {reply.strip()}")


def open_game(adb, serial):
    emit_progress("login", "正在打开明日方舟", state_dir=STATE, persist=True)
    bring_game_to_front(adb, serial)
    # MaaCore checks the screen shape during connect(). Account verification can
    # be portrait, so only the daily runner requires landscape before proceeding.
    deadline = time.monotonic() + 90
    last_beat = time.monotonic()
    while time.monotonic() < deadline:
        if time.monotonic() - last_beat >= 5:
            emit_progress("login", "正在等待游戏进入横屏画面", state_dir=STATE, persist=True)
            last_beat = time.monotonic()
        display = adb_command(adb, serial, "shell", "dumpsys", "window", "displays")
        match = re.search(r"\bcur=(\d+)x(\d+)", display)
        if match:
            width, height = map(int, match.groups())
            if width > height:
                if width * 9 != height * 16 or height < 720:
                    if needs_official_login(adb, serial):
                        raise LoginRequired("请在 MuMu 中完成账号登录或验证。")
                    raise ResolutionMismatchError(
                        f"MuMu game screen is {width}x{height}. Set the instance to 1920x1080 for MAA."
                    )
                return
        time.sleep(2)
    if needs_official_login(adb, serial):
        raise LoginRequired("请在 MuMu 中完成账号登录或验证。")
    raise RuntimeError("Arknights did not switch to landscape within 90 seconds.")


def write_json(path, payload):
    temporary = path.with_suffix(".tmp")
    write_text_synced(temporary, json.dumps(payload, ensure_ascii=False, indent=2))
    temporary.replace(path)


def launcher_running(mumu_dir):
    # Query Windows directly: querying the MuMu CLI after closing its UI can
    # start the launcher again on some versions.
    paths = output(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false); "
                    "(Get-Process -Name MuMuNxMain -ErrorAction SilentlyContinue).Path; exit 0"])
    return any(Path(path) == mumu_dir / "MuMuNxMain.exe" for path in paths.splitlines())


def shutdown_emulator(settings=None):
    settings = settings or load_config()
    mumu_dir = settings.mumu_dir
    instance = settings.instance

    def instances():
        devices = mumu_command(mumu_dir, "info", "-v", "all")
        if instance not in devices or any(
            not isinstance(device, dict) or device.get("error_code")
            or not isinstance(device.get("is_process_started"), bool)
            or not isinstance(device.get("is_android_started"), bool)
            for device in devices.values()
        ):
            raise RuntimeError("Could not verify the state of the MuMu instances before shutdown.")
        return devices

    def running(device):
        return device["is_process_started"] or device["is_android_started"]

    devices = instances()
    if running(devices[instance]):
        LOG.info("Shutting down MuMu instance %s.", instance)
        mumu_command(mumu_dir, "control", "-v", instance, "shutdown")
        deadline = time.monotonic() + 90
        while running((devices := instances())[instance]):
            if time.monotonic() >= deadline:
                raise RuntimeError(f"MuMu instance {instance} did not shut down within 90 seconds.")
            time.sleep(2)
    if any(running(device) for device in devices.values()):
        LOG.info("Another MuMu instance is active; keeping its launcher open.")
        return "kept_for_other_instances"
    if launcher_running(mumu_dir):
        mumu_command(mumu_dir, "main", "close")
        deadline = time.monotonic() + 30
        while launcher_running(mumu_dir):
            if time.monotonic() >= deadline:
                raise RuntimeError("The MuMu launcher did not close within 30 seconds.")
            time.sleep(1)
    return "closed"


def record_failure(state, attempt, kind):
    if not attempt.instance.isdecimal():
        return
    folder = state / "runs" / ("mumu-" + attempt.instance) / attempt.day
    try:
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "last_failure.json", {
            "stage": "Login" if kind == "login" else attempt.stage,
            "kind": kind,
            "updated_at": datetime.now(CST).isoformat(timespec="seconds"),
        })
    except OSError as exc:
        LOG.warning("Could not save failure state: %s", exc)


def clear_failure(state, attempt):
    if not attempt.instance.isdecimal():
        return
    path = state / "runs" / ("mumu-" + attempt.instance) / attempt.day / "last_failure.json"
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def finish_shutdown(marker, result, settings):
    if result.get("shutdown_finished_at"):
        return
    emit_progress("daily", "正在关闭模拟器", state_dir=STATE, persist=True)
    # The worker hosting MaaCore has already exited when run_module returns.
    result["mumu_launcher"] = shutdown_emulator(settings)
    result["shutdown_finished_at"] = datetime.now(CST).isoformat()
    write_json(marker, result)
    LOG.info("MAA worker exited and MuMu instance %s is off.", settings.instance)


def prepare_device(settings, attempt, check, *, checkpoint=None, start_note="开始日常，检查版本", note=None):
    """Update MAA, boot MuMu, check the game and bring it to landscape.

    Shared by the daily routine and one-off fights. Returns (adb, serial, game, recovered).
    note() receives history lines; it defaults to the daily journal.
    """
    if note is None:
        def note(text):
            record(STATE, attempt, text)
    day = attempt.day
    attempt.stage = "Maa"
    emit_progress("maa", "正在检查 MAA 更新", state_dir=STATE, persist=not check)
    LOG.info("Checking the official MAA stable release and resources.")
    if not check:
        note(start_note)
    run_module("maa_update.py", ["--install", settings.maa_dir] + (["--check"] if check else []), attempt, note=note)
    if not check:
        ensure_idle()
    attempt.stage = "Emulator"
    emit_progress("mumu", "正在启动模拟器", state_dir=STATE, persist=not check)
    recovered = False
    try:
        adb, serial = start_emulator(settings)
    except DeviceBootTimeout:
        if check or day != game_day():
            raise
        recovered = True
        note("MuMu 启动超时，正在重启此实例")
        emit_progress("mumu", "模拟器启动超时，正在重启", state_dir=STATE, persist=True)
        adb, serial = start_emulator(settings, restart=True)
    attempt.stage = "Game"
    emit_progress("game", "正在检查游戏版本", state_dir=STATE, persist=not check)
    LOG.info("Checking the Hypergryph Android client.")
    game = ensure_game(adb, serial, check_only=check, work_dir=STATE / "downloads")
    LOG.info("Arknights client: %s", json.dumps(game, ensure_ascii=False))
    if game["action"] == "install_required":
        LOG.info("当前实例尚未安装明日方舟官服，运行日常时将从鹰角官网下载。")
    if game["action"] == "installed":
        bring_game_to_front(adb, serial)
        raise LoginRequired("明日方舟官服已安装。请在 MuMu 中完成首次资源下载和账号登录，进入游戏首页后继续。")
    if not check:
        try:
            verify_resources(adb, serial, game["resource_version"])
        except (RuntimeError, ValueError, KeyError) as exc:
            # An old session left at the home screen needs to pass the game's
            # update screen again. StartUp launches the game after this stop.
            if isinstance(exc, ResourceDownloadInProgress):
                LOG.info("Waiting for the current game resource download.")
            else:
                LOG.info("Reopening Arknights to refresh its resources (%s).", exc)
                adb_command(adb, serial, "shell", "am", "force-stop", PACKAGE)
            progress = read_json(checkpoint) if checkpoint is not None else {}
            if progress:
                progress["queue_complete"] = False
                write_json(checkpoint, progress)
        attempt.stage = "StartUp"
        try:
            open_game(adb, serial)
        except ResolutionMismatchError:
            attempt.stage = "Resolution"
            raise
    return adb, serial, game, recovered


def daily_digest(settings, day):
    """Digest of what the daily routine does with these settings on this game day."""
    raw_bytes = (ROOT / "daily_tasks.json").read_bytes()
    tasks, _plan, fallback_stages, modified = apply_fight_plan(
        json.loads(raw_bytes.decode("utf-8-sig")),
        configured_plan=settings.fight_plan,
        use_expiring_medicine=settings.use_expiring_medicine,
        day=day,
        daily_options=parse_daily_options(settings),
    )
    return effective_profile_digest(raw_bytes, tasks, fallback_stages, modified=modified)


def fight_worth_retrying(result, checkpoint, settings, day):
    """Today's fight was skipped and the player has chosen something else since."""
    skipped = result.get("skipped")
    if not isinstance(skipped, dict) or "Fight" not in skipped:
        return False
    identity = read_json(checkpoint).get("identity")
    return isinstance(identity, list) and len(identity) == 3 and identity[2] != daily_digest(settings, day)


def run(check, attempt=None, *, profile_digest=None):
    if attempt is None:
        attempt = DailyAttempt(game_day())
    settings = attempt.settings or load_config()
    attempt.settings = settings
    attempt.instance = settings.instance
    day = attempt.day
    folder = STATE / "runs" / f"mumu-{settings.instance}" / day
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / "success.json"
    checkpoint = folder / "tasks.json"
    # An unreadable marker counts as absent: the checkpoint still knows what was done.
    done = read_json(marker)
    if done and not check and fight_worth_retrying(done, checkpoint, settings, day):
        LOG.info("The fight was skipped earlier and the settings changed since: trying it again.")
        marker.unlink()
        done = {}
    if done and not check:
        LOG.info("The routine already completed for game day %s.", day)
        clear_failure(STATE, attempt)
        attempt.stage = "Shutdown"
        finish_shutdown(marker, done, settings)
        return
    adb, serial, game, recovered = prepare_device(settings, attempt, check, checkpoint=checkpoint)
    args = ["--maa-dir", settings.maa_dir, "--adb", adb, "--serial", serial,
            "--client-type", "Official", "--checkpoint", checkpoint, "--parent-pid", str(os.getpid()),
            "--game-day", day]
    if settings.fight_plan:
        args += ["--fight-plan", settings.fight_plan]
    if settings.use_expiring_medicine:
        args += ["--use-expiring-medicine"]
    if settings.daily_options:
        args += ["--daily-options", settings.daily_options]
    if profile_digest is not None:
        if game_day() != day:
            raise InactiveLoginReminder("The game day ended before the daily queue resumed.")
        args += ["--expected-profile-sha256", profile_digest]
    attempt.stage = "Tasks"
    emit_progress("daily", "正在执行日常任务", state_dir=STATE, persist=not check)
    try:
        run_module("maa_run.py", args + (["--check"] if check else []), attempt)
    except DeviceConnectionError:
        if check or day != game_day() or recovered:
            raise
        LOG.warning("MuMu connection recovery: restarting instance %s and resuming with ADB touch.", settings.instance)
        record(STATE, attempt, problem(attempt.stage, attempt.diagnostic) + "；正在重启此实例并续跑")
        emit_progress("mumu", "连接中断，正在重启模拟器并续跑", state_dir=STATE, persist=True)
        attempt.diagnostic = ""
        attempt.stage = "Emulator"
        new_adb, new_serial = start_emulator(settings, restart=True)
        if (new_adb, new_serial) != (adb, serial):
            raise RuntimeError("MuMu device address changed; refusing to resume the previous queue.")
        open_game(adb, serial)
        if day != game_day():
            raise RuntimeError("游戏日已切换，结束上一日的恢复。")
        attempt.stage = "Tasks"
        emit_progress("daily", "正在继续执行日常任务", state_dir=STATE, persist=True)
        try:
            run_module("maa_run.py", args + ["--touch-mode", "adb"], attempt)
        except DeviceConnectionError:
            attempt.stage = "Device"
            raise
    if not check:
        progress = json.loads(checkpoint.read_text(encoding="utf-8"))
        if progress.get("queue_complete") is not True:
            raise RuntimeError("MAA did not confirm completion of its daily task queue.")
        attempt.stage = "Resources"
        game["active_resource_version"] = verify_resources(adb, serial, game["resource_version"])
        result = {"finished_at": datetime.now(CST).isoformat(), "game_day": day,
                  "maa": str(settings.maa_dir), "maa_version": core_version(settings.maa_dir),
                  "completed": progress["completed"], "game": game}
        if isinstance(progress.get("skipped"), dict) and progress["skipped"]:
            result["skipped"] = progress["skipped"]
        write_json(marker, result)
        clear_failure(STATE, attempt)
        attempt.stage = "Shutdown"
        finish_shutdown(marker, result, settings)
        LOG.info("Daily routine completed for %s.", day)


FIGHT_STAGE_PATTERN = STAGE_PATTERN
MAX_FIGHT_TIMES = 999
MAX_SANITY_ITEMS = 99
# 集成战略 and 生息演算 (MAA task protocol). Themes in the order the game released them.
ROGUE_THEMES = {"Phantom": "傀影与猩红孤钻", "Mizuki": "水月与深蓝之树", "Sami": "探索者的银凇止境",
                "Sarkaz": "萨卡兹的无终奇语", "JieGarden": "岁的界园志异", "BlackFlow": "黑流树海"}
ROGUE_MODES = {0: "刷等级", 1: "刷源石锭", 4: "凹开局"}
MAX_ROGUE_RUNS = 99
ROGUE_LIMIT_MINUTES = 720  # Many runs can take days: stop after this long, as a normal finish.
RECLAIM_MODES = {0: "进出关卡刷点数", 1: "做道具刷点数"}
RECLAIM_MINUTES = (60, 120, 240)


class InvalidRequest(ValueError):
    """What was asked for cannot be run: an unknown stage, theme or amount."""


class SanityItemsNotConfirmed(InvalidRequest):
    """Raised when a one-off fight asks for Originite Prime or potions without confirmation."""


def fight_profile(stage, times=None, *, medicine=0, stone=0, use_expiring_medicine=False,
                  allow_sanity_items=False):
    """Build a StartUp + Fight profile for one-off fights.

    The safety rule lives here, not in any prompt: spending Originite Prime or
    ordinary potions needs allow_sanity_items, which only an explicit user
    confirmation sets.
    """
    stage = str(stage or "").strip().upper()
    if stage == "LAST":
        stage = ""  # MAA's empty stage: whatever the game last fought.
    elif not FIGHT_STAGE_PATTERN.fullmatch(stage):
        raise InvalidRequest(f"无法识别的关卡名：{stage or '（空）'}")
    if times is not None and not (isinstance(times, int) and 1 <= times <= MAX_FIGHT_TIMES):
        raise InvalidRequest(f"作战次数需在 1 到 {MAX_FIGHT_TIMES} 之间")
    for label, value in (("理智药", medicine), ("源石", stone)):
        if not (isinstance(value, int) and 0 <= value <= MAX_SANITY_ITEMS):
            raise InvalidRequest(f"{label}数量需在 0 到 {MAX_SANITY_ITEMS} 之间")
    if (medicine or stone) and not allow_sanity_items:
        raise SanityItemsNotConfirmed("使用理智药或源石需要先确认。")
    fight = {"stage": stage, "medicine": medicine, "stone": stone,
             "medicine_expire_days": 2 if use_expiring_medicine else 0}
    # With a fixed count, one battle per run keeps "打3次" at exactly three battles.
    if times is None:
        fight["series"] = 0
    else:
        fight["series"] = 1
        fight["times"] = times
    return {"StartUp": {}, "Fight": fight}


def rogue_profile(theme, mode, runs):
    """StartUp + Roguelike with MAA's default squad, roles and core operator."""
    if theme not in ROGUE_THEMES:
        raise InvalidRequest(f"无法识别的集成战略主题：{theme}")
    if mode not in ROGUE_MODES:
        raise InvalidRequest(f"无法识别的集成战略玩法：{mode}")
    if not (isinstance(runs, int) and 1 <= runs <= MAX_ROGUE_RUNS):
        raise InvalidRequest(f"局数需在 1 到 {MAX_ROGUE_RUNS} 之间")
    rogue = {"theme": theme, "mode": mode, "starts_count": runs, "investment_enabled": True}
    if mode == 1:
        rogue["stop_when_investment_full"] = True  # Ingots beyond the cap are wasted.
    return {"StartUp": {}, "Roguelike": rogue}


def reclaim_profile(mode):
    """StartUp + Reclamation on 沙洲遗闻, the theme MAA still farms points on."""
    if mode not in RECLAIM_MODES:
        raise InvalidRequest(f"无法识别的生息演算玩法：{mode}")
    reclaim = {"theme": "Tales", "mode": mode}
    if mode == 1:
        reclaim["tools_to_craft"] = ["荧光棒"]
    return {"StartUp": {}, "Reclamation": reclaim}


def fight_note(folder, text):
    try:
        with (folder / "history.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps([datetime.now(CST).isoformat(timespec="seconds"), text], ensure_ascii=False) + "\n")
    except OSError as exc:
        LOG.warning("Could not save fight history: %s", exc)


def run_fight(stage, times=None, *, medicine=0, stone=0, allow_sanity_items=False, attempt=None):
    """Fight one stage outside the daily queue. The emulator stays on afterwards."""
    if attempt is None:
        attempt = DailyAttempt(game_day())
    settings = attempt.settings or load_config()
    attempt.settings = settings
    profile = fight_profile(stage, times, medicine=medicine, stone=stone,
                            use_expiring_medicine=settings.use_expiring_medicine,
                            allow_sanity_items=allow_sanity_items)
    stage = profile["Fight"]["stage"]
    name = stage or "上次作战"
    label = f"{name} ×{times}" if times else f"{name}（用完理智）"
    progress = run_oneoff(profile, "开始作战：" + label, "正在作战：" + label, attempt)
    skipped = progress.get("skipped") if isinstance(progress.get("skipped"), dict) else {}
    result = {"stage": name, "times": times, "medicine": medicine, "stone": stone,
              "finished_at": datetime.now(CST).isoformat(), "skipped": skipped.get("Fight", "")}
    write_json(attempt.fight_folder / "result.json", result)
    fight_note(attempt.fight_folder, ("作战未进行：" + result["skipped"]) if result["skipped"] else "作战完成：" + label)
    LOG.info("One-off fight finished: %s", json.dumps(result, ensure_ascii=False))
    return result


def award_profile(settings):
    """Collect rewards only, with the mail choice from the 日常 page."""
    award = {"award": True}
    if (parse_daily_options(settings) or {}).get("award_mail") is True:
        award["mail"] = True
    return {"StartUp": {}, "Award": award}


def run_award(attempt=None):
    """Collect rewards outside the daily queue. The emulator stays on afterwards."""
    if attempt is None:
        attempt = DailyAttempt(game_day())
    settings = attempt.settings or load_config()
    attempt.settings = settings
    run_oneoff(award_profile(settings), "开始领取奖励", "正在领取奖励", attempt)
    write_json(attempt.fight_folder / "result.json", {"award": True, "finished_at": datetime.now(CST).isoformat()})
    fight_note(attempt.fight_folder, "已领取奖励")
    LOG.info("Rewards collected outside the daily queue.")
    return {"award": True}


def run_rogue(theme, mode, runs, attempt=None):
    """Play 集成战略 for a number of runs. The emulator stays on afterwards."""
    if attempt is None:
        attempt = DailyAttempt(game_day())
    profile = rogue_profile(theme, mode, runs)
    attempt.settings = attempt.settings or load_config()
    label = f"集成战略 {ROGUE_THEMES[theme]} · {ROGUE_MODES[mode]} · {runs} 局"
    run_oneoff(profile, "开始" + label, "正在打" + label, attempt,
               timeout_minutes=ROGUE_LIMIT_MINUTES + 30, time_limit_minutes=ROGUE_LIMIT_MINUTES)
    write_json(attempt.fight_folder / "result.json", {"rogue": theme, "mode": mode, "runs": runs,
                                                       "finished_at": datetime.now(CST).isoformat()})
    fight_note(attempt.fight_folder, label + " 打完了（或打满 12 小时）")
    return {"rogue": theme, "mode": mode, "runs": runs}


def run_reclaim(mode, minutes, attempt=None):
    """Farm 生息演算 points for a while, then stop. The emulator stays on afterwards."""
    if attempt is None:
        attempt = DailyAttempt(game_day())
    profile = reclaim_profile(mode)
    if minutes not in RECLAIM_MINUTES:
        raise InvalidRequest("时长只能选 1、2 或 4 小时")
    attempt.settings = attempt.settings or load_config()
    label = f"生息演算 · {RECLAIM_MODES[mode]} · {minutes // 60} 小时"
    run_oneoff(profile, "开始" + label, "正在刷" + label, attempt,
               timeout_minutes=minutes + 30, time_limit_minutes=minutes)
    write_json(attempt.fight_folder / "result.json", {"reclaim": mode, "minutes": minutes,
                                                       "finished_at": datetime.now(CST).isoformat()})
    fight_note(attempt.fight_folder, label + " 刷完了")
    return {"reclaim": mode, "minutes": minutes}


def run_oneoff(profile, start_note, progress_label, attempt, *, timeout_minutes=None, time_limit_minutes=None):
    """Run a StartUp + one task profile on the configured emulator; returns MAA's checkpoint."""
    settings = attempt.settings
    attempt.instance = settings.instance
    folder = (STATE / "runs" / f"mumu-{settings.instance}" / attempt.day / "fights"
              / datetime.now(CST).strftime("%H%M%S"))
    folder.mkdir(parents=True, exist_ok=True)
    tasks_file = folder / "profile.json"
    write_json(tasks_file, profile)
    checkpoint = folder / "tasks.json"
    attempt.fight_folder = folder

    def note(text):
        fight_note(folder, text)

    adb, serial, _game, _recovered = prepare_device(settings, attempt, False, start_note=start_note, note=note)
    args = ["--maa-dir", settings.maa_dir, "--adb", adb, "--serial", serial,
            "--client-type", "Official", "--checkpoint", checkpoint, "--parent-pid", str(os.getpid()),
            "--game-day", attempt.day, "--tasks", tasks_file, "--fight-plan", "custom"]
    if timeout_minutes:
        args += ["--timeout-minutes", str(timeout_minutes)]
    if time_limit_minutes:
        args += ["--time-limit-minutes", str(time_limit_minutes)]
    attempt.stage = "Tasks"
    emit_progress("daily", progress_label, state_dir=STATE, persist=True)
    run_module("maa_run.py", args, attempt, note=note)
    progress = json.loads(checkpoint.read_text(encoding="utf-8"))
    if progress.get("queue_complete") is not True:
        raise RuntimeError("MAA did not confirm completion of the run.")
    return progress


def reminder_settings(day, instance, token):
    # Validate all external fields before deriving a filesystem path. The
    # selected instance in the GUI may have changed since the alert was sent.
    if (day != game_day() or not re.fullmatch(r"0|[1-9][0-9]{0,8}", instance)
            or not re.fullmatch(r"[a-f0-9]{32}", token)):
        return None
    try:
        config = load_config()
    except (OSError, ValueError):
        return None
    settings = dataclasses.replace(config, instance=instance)
    folder = STATE / "runs" / ("mumu-" + instance) / day
    if (folder / "success.json").exists() or not valid_ticket(STATE, day, settings, token):
        return None
    return settings


@contextlib.contextmanager
def resume_lease(reminder):
    day, instance, _ = reminder

    def still_pending():
        return reminder_settings(*reminder) is not None

    if not still_pending():
        raise InactiveLoginReminder("The login reminder expired or has already been resolved.")
    folder = notification_folder(STATE, DailyAttempt(day, instance))
    # Only one click waits for the active daily runner to release its lock.
    with file_lock(folder / "resume.lock"), file_lock(STATE / "run.lock", still_pending):
        if not still_pending():
            raise InactiveLoginReminder("The login reminder was resolved while another run finished.")
        yield


def probe_home(settings, adb, serial):
    # Unload the template matcher and its MAA DLLs before the updater or daily
    # worker needs the installation. No screenshots leave the probe process.
    command = [Path(sys.executable).with_name("python.exe"), "-B", "-X", "utf8",
               ROOT / "home_screen.py", "--maa-dir", settings.maa_dir, "--adb", adb, "--serial", serial]
    try:
        result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, timeout=25, text=True, encoding="utf-8",
                                errors="replace", creationflags=subprocess.CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        return False
    if result.returncode not in (0, 1):
        raise RuntimeError("Could not check the Arknights home screen: " + result.stderr.strip()[-300:])
    return result.returncode == 0


def resume_login(attempt, reminder):
    settings = reminder_settings(*reminder)
    if settings is None:
        raise InactiveLoginReminder("The login reminder is no longer current.")
    attempt.settings, attempt.instance = settings, settings.instance
    # Windows dismisses a clicked toast. Re-arm delivery if the PC is restarted
    # while waiting, or if the user needs another 30-minute login window.
    marker = notification_folder(STATE, attempt) / "login.sent"
    marker.write_text("", encoding="ascii")
    attempt.stage = "Emulator"
    adb, serial = start_emulator(settings)
    mumu_command(settings.mumu_dir, "control", "-v", settings.instance, "show_window")
    attempt.stage = "Game"
    bring_game_to_front(adb, serial)
    attempt.stage = "Home"
    LOG.info("Waiting for the Arknights home screen on MuMu instance %s.", settings.instance)
    deadline = time.monotonic() + LOGIN_WAIT_SECONDS
    consecutive = 0
    while time.monotonic() < deadline:
        if reminder_settings(*reminder) != settings:
            raise InactiveLoginReminder("The login reminder expired while waiting for the home screen.")
        consecutive = consecutive + 1 if probe_home(settings, adb, serial) else 0
        if time.monotonic() >= deadline:
            break
        if consecutive == 2:
            digest = daily_digest(settings, attempt.day)
            if reminder_settings(*reminder) != settings:
                raise InactiveLoginReminder("The login reminder expired before the daily routine resumed.")
            LOG.info("Confirmed the home screen. Resuming the daily queue for %s.", attempt.day)
            run(False, attempt, profile_digest=digest)
            return
        time.sleep(min(4, max(0, deadline - time.monotonic())))
    raise LoginRequired("等待游戏首页超时。点新的登录提醒可继续等待。")


def consume_probe_signal(probe_file):
    if probe_file is None:
        return None
    path = Path(probe_file)
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip().lower()
    except FileNotFoundError:
        return None
    except OSError:
        return None
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return "cancel" if text == "cancel" else "probe"


def wait_login(attempt, probe_file=None):
    attempt.stage = "Config"
    settings = load_config()
    attempt.settings, attempt.instance = settings, settings.instance
    emit_event({"event": "login_wait", "phase": "opening"})
    emit_progress("login", "正在打开模拟器和游戏", state_dir=STATE, persist=True)
    attempt.stage = "Emulator"
    adb, serial = start_emulator(settings)
    mumu_command(settings.mumu_dir, "control", "-v", settings.instance, "show_window")
    attempt.stage = "Game"
    bring_game_to_front(adb, serial)
    attempt.stage = "Home"
    LOG.info("Waiting for the Arknights home screen on MuMu instance %s (GUI).", settings.instance)
    emit_event({"event": "login_wait", "phase": "waiting"})
    emit_progress("login", "等待登录游戏并进入首页", state_dir=STATE, persist=True)
    deadline = time.monotonic() + LOGIN_WAIT_SECONDS
    consecutive = 0
    manual = False
    while time.monotonic() < deadline:
        signal = consume_probe_signal(probe_file)
        if signal == "cancel":
            raise LoginRequired("已取消等待登录。")
        if signal == "probe":
            manual = True
        matched = probe_home(settings, adb, serial)
        if time.monotonic() >= deadline and not matched:
            break
        if matched:
            consecutive += 1
            emit_event({"event": "login_probe", "matched": True, "consecutive": consecutive, "manual": manual})
            manual = False
            if consecutive >= 2:
                LOG.info("Confirmed the home screen (GUI). Resuming the daily queue for %s.", attempt.day)
                emit_event({"event": "login_confirmed"})
                emit_progress("daily", "已识别到游戏首页，正在继续执行日常", state_dir=STATE, persist=True)
                run(False, attempt)
                return
            wait_seconds = min(1.5, max(0.0, deadline - time.monotonic()))
        else:
            # After a match the window says it is confirming; tell it that this did not hold.
            manual = manual or consecutive > 0
            consecutive = 0
            if manual:
                emit_event({"event": "login_probe", "matched": False, "consecutive": 0, "manual": True})
                manual = False
            wait_seconds = min(4.0, max(0.0, deadline - time.monotonic()))
        end_wait = time.monotonic() + wait_seconds
        while time.monotonic() < end_wait:
            signal = consume_probe_signal(probe_file)
            if signal == "cancel":
                raise LoginRequired("已取消等待登录。")
            if signal == "probe":
                manual = True
                break
            step = min(0.25, max(0.0, end_wait - time.monotonic()))
            if step > 0:
                time.sleep(step)
    raise LoginRequired("等待游戏首页超时。")


GAME_NOTES = {"current": "这个模拟器里已经有了", "installed": "已装进这个模拟器", "updated": "已更新到最新版"}


def setup_game(apk=None):
    """First-run guide: make sure the chosen instance has the current official client."""
    settings = load_config()
    emit_setup_row("game", "busy", "正在看这个模拟器里有没有游戏…")
    adb, serial = start_emulator(settings)
    work = STATE / "downloads"
    status = ensure_game(adb, serial, check_only=True, work_dir=work)
    if status["action"] != "current":
        emit_setup_row("game", "busy", "没有，正在从鹰角官网下载并装上" if status["action"] == "install_required"
                       else "版本旧了，正在更新")
        status = ensure_game(adb, serial, work_dir=work, apk=apk)
    if apk and status["action"] in ("installed", "updated"):
        Path(apk).unlink(missing_ok=True)
    emit_setup_row("game", "ok", GAME_NOTES[status["action"]])
    return status


def startup_only(settings, adb, serial):
    """Run MAA's StartUp alone: it taps through the title screen, notices and sign-in popups."""
    raw = json.loads((ROOT / "daily_tasks.json").read_bytes().decode("utf-8-sig"))
    tasks = STATE / "setup-startup.json"
    write_json(tasks, {"StartUp": raw["StartUp"]})
    try:
        run_module("maa_run.py", ["--maa-dir", settings.maa_dir, "--adb", adb, "--serial", serial,
                                  "--client-type", "Official", "--tasks", tasks, "--parent-pid", str(os.getpid())],
                   note=lambda text: LOG.info("%s", text))
        return True
    except (LoginRequired, RuntimeError, DeviceConnectionError) as exc:
        LOG.info("StartUp did not reach the home screen yet: %s", exc)
        return False


def setup_login(probe_file=None, *, startup_every=45):
    """First-run guide: open the emulator and game, get the player logged in, stop at the home screen.

    A remembered account is handled by MAA alone. Otherwise the player logs in; the notices
    and sign-in popups after that are MAA's job, not theirs.
    """
    settings = load_config()
    emit_setup_row("emu", "busy", "正在打开模拟器…")
    emit_setup_row("game", "wait", "等模拟器打开")
    emit_setup_row("login", "wait", "等游戏打开")
    adb, serial = start_emulator(settings)
    mumu_command(settings.mumu_dir, "control", "-v", settings.instance, "show_window")
    emit_setup_row("emu", "ok", "已打开")
    emit_setup_row("game", "busy", "正在打开游戏…（第一次打开会先下载资源）")
    bring_game_to_front(adb, serial)
    deadline = time.monotonic() + LOGIN_WAIT_SECONDS
    asked = logged_in = False
    consecutive = 0
    next_startup = time.monotonic() + 20
    while time.monotonic() < deadline:
        signal = consume_probe_signal(probe_file)
        if signal == "cancel":
            raise LoginRequired("已取消等待登录。")
        if signal == "probe":
            next_startup = 0  # The player says they are in: clear popups now instead of waiting.
        if needs_official_login(adb, serial):
            consecutive = 0
            if not asked:
                asked = True
                emit_setup_row("game", "ok", "已到登录界面")
                emit_setup_row("login", "user", "请在模拟器窗口里登录账号")
                emit_event({"event": "setup_login", "phase": "login"})
            time.sleep(3)
            continue
        if asked and not logged_in:
            logged_in = True
            emit_setup_row("login", "busy", "已登录，正在关掉公告和签到…")
            next_startup = 0
        if probe_home(settings, adb, serial):
            consecutive += 1
            if consecutive >= 2:
                if not asked:
                    emit_setup_row("game", "ok", "账号是记住的，已进入游戏")
                emit_setup_row("login", "ok", "已进入游戏首页")
                emit_event({"event": "setup_login", "phase": "home", "remembered": not asked})
                return {"remembered": not asked}
            time.sleep(1.5)
            continue
        consecutive = 0
        if time.monotonic() >= next_startup:
            if not asked:
                emit_setup_row("login", "busy", "正在点“开始唤醒”，关掉公告和签到…")
            startup_only(settings, adb, serial)
            next_startup = time.monotonic() + startup_every
        time.sleep(3)
    raise LoginRequired("等待游戏首页超时。")


def main_setup(args):
    configure_logging(game_day())
    try:
        with single_run():
            result = setup_game(args.apk) if args.setup_game else setup_login(args.probe_file)
    except AlreadyRunning as exc:
        LOG.warning("%s", exc)
        return EXIT_ALREADY_RUNNING
    except LoginRequired as exc:
        LOG.info("%s", exc)
        return 3
    except Exception as exc:
        LOG.exception("First-run setup step failed.")
        emit_setup_row("login" if args.setup_login else "game", "fail", str(exc) or type(exc).__name__)
        return 1
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


def dispatch_launcher_update():
    try:
        powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        subprocess.Popen(
            [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", ROOT / "launcher-update.ps1", "-Mode", "Scheduled", "-ParentId", str(os.getpid())],
            cwd=STATE, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except (KeyError, OSError) as exc:
        LOG.warning("Could not start the launcher update check: %s", exc)


def configure_logging(day):
    logs = STATE / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    log_path = logs / f"{day}.log"
    handlers = [logging.FileHandler(log_path, encoding="utf-8")]
    if sys.stdout is not None:
        handlers.append(logging.StreamHandler(sys.stdout))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=handlers)


def main_fight(args):
    """Entry for one-off fights: same lock and logging as the daily run, no toast notifications."""
    attempt = DailyAttempt(game_day())
    try:
        configure_logging(attempt.day)
        with single_run():
            try:
                if args.award:
                    run_award(attempt)
                elif args.rogue:
                    run_rogue(args.rogue, args.mode, args.runs, attempt)
                elif args.reclaim is not None:
                    run_reclaim(args.reclaim, args.minutes, attempt)
                else:
                    result = run_fight(args.fight, args.times, medicine=args.medicine, stone=args.stone,
                                       allow_sanity_items=args.confirm_sanity_items, attempt=attempt)
                    if result["skipped"]:
                        return EXIT_NOT_FOUGHT
            except Exception as exc:
                login = isinstance(exc, LoginRequired)
                if isinstance(exc, InvalidRequest):
                    LOG.error("%s", exc)
                    emit_error("Fight", kind="invalid")
                    return 1
                if login:
                    LOG.info("%s", exc)
                    emit_error("Login", kind="login")
                else:
                    LOG.exception("One-off fight failed during %s.", attempt.stage)
                    emit_error(attempt.stage, kind="failure")
                folder = getattr(attempt, "fight_folder", None)
                if folder is not None:
                    fight_note(folder, "等待登录" if login else problem(attempt.stage, attempt.diagnostic + " " + str(exc)))
                return 3 if login else 1
            finally:
                clear_active_run(state_dir=STATE)
    except AlreadyRunning as exc:
        LOG.warning("%s", exc)
        return EXIT_ALREADY_RUNNING
    except Exception:
        LOG.exception("Could not initialize the one-off fight.")
        return 1
    return 0


def main(*, installed=False):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="Check versions and task setup without playing.")
    mode.add_argument("--resume-login", nargs=3, metavar=("GAME_DAY", "INSTANCE", "TICKET"),
                      help=argparse.SUPPRESS)
    mode.add_argument("--wait-login", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--fight", metavar="STAGE", help="Fight one stage outside the daily queue (LAST: the last stage fought).")
    mode.add_argument("--award", action="store_true", help="Collect rewards outside the daily queue.")
    mode.add_argument("--rogue", metavar="THEME", choices=list(ROGUE_THEMES),
                      help="Play 集成战略 on this theme (with --mode and --runs).")
    mode.add_argument("--reclaim", metavar="MODE", type=int, choices=list(RECLAIM_MODES),
                      help="Farm 生息演算 points: 0 enter/leave stages, 1 craft items (with --minutes).")
    parser.add_argument("--mode", type=int, default=0, help="With --rogue: 0 level, 1 ingots, 4 starts.")
    parser.add_argument("--runs", type=int, default=5, help="With --rogue: number of runs.")
    parser.add_argument("--minutes", type=int, default=60, help="With --reclaim: 60, 120 or 240.")
    mode.add_argument("--setup-game", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--setup-login", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--apk", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--times", type=int, help="With --fight: number of battles (default: until sanity runs out).")
    parser.add_argument("--medicine", type=int, default=0, help="With --fight: sanity potions to use.")
    parser.add_argument("--stone", type=int, default=0, help="With --fight: Originite Prime to use.")
    parser.add_argument("--confirm-sanity-items", action="store_true",
                        help="With --fight: the user confirmed spending potions or Originite Prime.")
    parser.add_argument("--probe-file", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fight is None and (args.times is not None or args.medicine or args.stone or args.confirm_sanity_items):
        parser.error("--times, --medicine, --stone and --confirm-sanity-items need --fight")
    if args.fight is not None or args.award or args.rogue or args.reclaim is not None:
        return main_fight(args)
    if args.setup_game or args.setup_login:
        return main_setup(args)
    scheduled = (Path(sys.executable).name.lower() == "pythonw.exe" and not gui_enabled()
                 and not (args.check or args.resume_login or args.wait_login))
    if not scheduled:
        return main_daily(args, installed)
    code = run_with_retries(args, installed)
    if installed and code != EXIT_ALREADY_RUNNING:
        dispatch_launcher_update()
    return code


def run_with_retries(args, installed):
    """The scheduled run: after a failure, try again twice with 15 minutes in between."""
    day = game_day()
    code = main_daily(args, installed)
    for number in range(1, SCHEDULED_RETRIES + 1):
        if code != 1:  # Done, waiting for the player to log in, or something else is running.
            break
        LOG.info("Trying again in %d minutes (%d of %d).", SCHEDULED_RETRY_SECONDS // 60, number, SCHEDULED_RETRIES)
        time.sleep(SCHEDULED_RETRY_SECONDS)
        if game_day() != day:
            break
        code = main_daily(args, installed)
    return code


def main_daily(args, installed):
    attempt = DailyAttempt(game_day())
    try:
        configure_logging(attempt.day)
        with (resume_lease(args.resume_login) if args.resume_login else single_run()):
            try:
                if args.resume_login:
                    resume_login(attempt, args.resume_login)
                elif args.wait_login:
                    wait_login(attempt, args.probe_file)
                else:
                    run(args.check, attempt)
            except InactiveLoginReminder:
                raise
            except Exception as exc:
                login = isinstance(exc, LoginRequired)
                if login:
                    if args.resume_login and reminder_settings(*args.resume_login) != attempt.settings:
                        raise InactiveLoginReminder("The original login request expired.") from exc
                    LOG.info("%s", exc)
                    emit_error("Login", kind="login")
                else:
                    LOG.exception("Daily run failed during %s.", attempt.stage)
                    emit_error(attempt.stage, kind="failure")
                if not args.check:
                    record(STATE, attempt, "等待登录" if login else problem(attempt.stage, attempt.diagnostic + " " + str(exc)))
                    record_failure(STATE, attempt, "login" if login else "failure")
                    if not (login and gui_enabled()):
                        ticket = None
                        if installed and login and attempt.settings is not None:
                            try:
                                ticket = issue_ticket(STATE, attempt.day, attempt.settings)
                            except (OSError, ValueError) as issue_error:
                                LOG.warning("Could not prepare login recovery: %s", issue_error)
                        notify_once(STATE, attempt, "Login" if login else "Failure", ticket)
                return 3 if login else 1
            finally:
                clear_active_run(state_dir=STATE)
            if not args.check:
                clear_failure(STATE, attempt)
                clear_resolved(STATE, attempt)
                if attempt.instance != "unconfigured":
                    clear_resolved(STATE, DailyAttempt(attempt.day))
    except InactiveLoginReminder as exc:
        LOG.info("%s", exc)
        return 0
    except AlreadyRunning as exc:
        LOG.warning("%s", exc)
        return EXIT_ALREADY_RUNNING
    except Exception:
        LOG.exception("Could not initialize the daily run.")
        if not args.check:
            notify_once(STATE, attempt, "Failure")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(installed=install_marker is not None))
