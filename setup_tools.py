"""Find local components and prepare official Windows downloads for the setup UI."""

import argparse
from contextlib import contextmanager, redirect_stdout
import hashlib
import io
from itertools import chain
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
import winreg

from maa_config import CONFIG_FILE, STATE_DIR
from game_update import download_latest_apk
from maa_update import (acquire_update_lock, core_version, extract, release_info, release_zip, restore_interrupted,
                        version_usable)
from mad_progress import emit_progress, emit_setup_row, heartbeat


# mumu.163.com/download/ → ADL channel gw_win → Windows, mainland China.
MUMU_DOWNLOAD = "https://mumu.nie.netease.com/api/dl/win?channel=gw-win"
MUMU_PUBLISHER = "NetEase (Hangzhou) Network Co., Ltd"
MAA_FILES = ("MAA.exe", "MaaCore.dll", "Python/asst/asst.py", "resource/version.json")
MUMU_FILES = ("mumu-cli.exe", "adb.exe")
INSTANCE_RETRY_SECONDS = 120
MUMU_WAIT_SECONDS = 20 * 60
MANAGED_MAA = STATE_DIR / "components" / "MAA"


def progress(message):
    print(message, file=sys.stderr, flush=True)


def powershell(script, *, env=None, timeout=30):
    script = "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); " + script
    system_shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0"
    # PowerShell 7 parents can export incompatible modules into Windows PowerShell 5.
    # Use the system cmdlets when resolving shortcuts and checking signatures.
    child_env = dict(os.environ if env is None else env, PSModulePath=str(system_shell / "Modules"))
    result = subprocess.run(
        [system_shell / "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, encoding="utf-8", errors="replace", timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW, env=child_env,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or "Windows 系统查询失败")
    return result.stdout.strip()


def discovery_paths(script, deadline=None):
    timeout = 30 if deadline is None else min(30, deadline - time.monotonic())
    if timeout <= 0:
        return []
    try:
        return powershell(script, timeout=timeout).splitlines()
    except (OSError, subprocess.TimeoutExpired, RuntimeError):
        return []


def saved_paths(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError, OSError):
        return []
    if not isinstance(data, dict):
        return []
    return [value for key in ("maa_dir", "mumu_dir")
            if isinstance(value := data.get(key), str) and value.strip()]


def registry_paths():
    uninstall = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                parent = winreg.OpenKey(hive, uninstall, 0, winreg.KEY_READ | view)
            except OSError:
                continue
            with parent:
                for i in range(winreg.QueryInfoKey(parent)[0]):
                    try:
                        key = winreg.OpenKey(parent, winreg.EnumKey(parent, i))
                        with key:
                            name = winreg.QueryValueEx(key, "DisplayName")[0]
                            if not re.search(r"MuMu|MaaAssistantArknights|\bMAA\b", str(name), re.I):
                                continue
                            for field in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    value = winreg.QueryValueEx(key, field)[0]
                                except OSError:
                                    continue
                                if not isinstance(value, str):
                                    continue
                                match = re.match(r'^\s*(?:"([^"]+)"|(.+?\.(?:exe|ico))(?=[,\s]|$))', value, re.I)
                                yield (match[1] or match[2]) if match else value.strip()
                    except OSError:
                        continue


def common_paths():
    # Probe exact product directories on mounted fixed drives; never walk their contents.
    import ctypes
    drive_type = ctypes.windll.kernel32.GetDriveTypeW
    drive_type.argtypes = [ctypes.c_wchar_p]
    volumes = [Path(f"{letter}:/") for letter in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
               if drive_type(f"{letter}:\\") == 3]
    programs = [Path(v) for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA")
                if (v := os.environ.get(key))]
    if "LOCALAPPDATA" in os.environ:
        programs.append(Path(os.environ["LOCALAPPDATA"]) / "Programs")
    for drive in volumes:
        programs.extend((drive, drive / "Program Files", drive / "Program Files (x86)", drive / "Tools"))
    for root in dict.fromkeys(programs):
        for name in ("MAA", "MaaArknightsAssistant", "MaaAssistantArknights", "Netease/MuMu",
                     "Netease/MuMuPlayer", "MuMu", "MuMuPlayer"):
            yield root / name
    for root in (Path.home() / "Desktop", Path.home() / "Downloads"):
        if root.is_dir():
            yield from root.glob("MAA*")


def install_folder(path, kind):
    if not path:
        return None
    folder = Path(os.path.expandvars(str(path))).expanduser()
    if not folder.is_absolute():
        return None
    try:
        if folder.is_file():
            folder = folder.parent
        if kind == "maa":
            candidates, required = (folder,), MAA_FILES
        else:
            candidates, required = (folder, folder / "nx_main"), MUMU_FILES
        return next((entry.resolve() for entry in candidates
                     if all((entry / file).is_file() for file in required)), None)
    except (OSError, ValueError):
        return None


def detect_arknights_installed(directory, index, running):
    """Best-effort check whether Arknights (Official) is installed on an instance."""
    if running:
        try:
            result = subprocess.run(
                [directory / "mumu-cli.exe", "control", "-v", str(index), "app", "info", "-i", "com.hypergryph.arknights"],
                capture_output=True, encoding="utf-8", errors="replace",
                timeout=8, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            if result.returncode == 0:
                text = (result.stdout or "").strip()
                if text:
                    try:
                        parsed = json.loads(text.lstrip("\ufeff"))
                        if isinstance(parsed, dict):
                            entry = parsed.get(str(index), parsed)
                            if isinstance(entry, dict):
                                if entry.get("error_code") not in (None, 0, "0") or entry.get("errcode") not in (None, 0, "0"):
                                    return False
                                if entry.get("version") or entry.get("app_name") or entry.get("package_name") == "com.hypergryph.arknights":
                                    return True
                    except ValueError:
                        if "com.hypergryph.arknights" in text:
                            return True
                return False
        except (OSError, subprocess.TimeoutExpired):
            pass
    # Fallback for stopped instances: if this tool has previously recorded runs for it, it has Arknights.
    runs_dir = STATE_DIR / "runs" / f"mumu-{index}"
    if runs_dir.is_dir() and any(runs_dir.iterdir()):
        return True
    return None


def list_instances(directory, *, timeout=60):
    result = subprocess.run([directory / "mumu-cli.exe", "info", "-v", "all"],
                            capture_output=True, encoding="utf-8", errors="replace",
                            timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError("已找到 MuMu，但查询实例失败：" + (result.stderr or result.stdout).strip()[-400:])

    def unique_keys(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError("实例列表包含重复字段或编号")
        return obj

    try:
        data = json.loads(result.stdout.lstrip("\ufeff"), object_pairs_hook=unique_keys)
        if not isinstance(data, dict) or any(not isinstance(v, dict) for v in data.values()):
            raise ValueError("无效的实例列表")
        instances = {}
        for key, device in data.items():
            if (key.lower() in {"error", "errors", "error_code", "errcode", "error_msg", "errmsg"}
                    or any(device.get(code) not in (None, 0, "0") for code in ("error_code", "errcode"))):
                raise ValueError(f"读取实例 {key} 失败")
            if not any(field in device for field in ("index", "name", "is_process_started", "is_android_started")):
                raise ValueError(f"实例 {key} 缺少状态或身份信息")
            raw_index = device.get("index", key)
            if not re.fullmatch(r"[0-9]+", str(raw_index)):
                raise ValueError(f"无效的实例编号：{raw_index}")
            index = int(raw_index)
            if index in instances:
                raise ValueError(f"重复的实例编号：{index}")
            running = bool(device.get("is_process_started") or device.get("is_android_started"))
            has_arknights = detect_arknights_installed(directory, index, running)
            instances[index] = {
                "index": index,
                "name": str(device.get("name") or f"MuMu {index}"),
                "running": running,
                "has_arknights": has_arknights,
            }
        return [instances[index] for index in sorted(instances)]
    except (ValueError, TypeError) as exc:
        raise RuntimeError(f"MuMu 实例列表格式异常：{exc}") from exc


def installation_paths(deadline=None):
    yield from saved_paths(CONFIG_FILE)
    yield from saved_paths(STATE_DIR / "config.local.json")
    yield STATE_DIR / "components" / "MAA"
    # A new portable release can live beside a previously scheduled checkout.
    workdirs = discovery_paths(r"""
        try {
            $service = New-Object -ComObject Schedule.Service
            $service.Connect()
            $task = $service.GetFolder('\').GetTask('MAA-Arknights-Daily')
            foreach ($action in $task.Definition.Actions) {
                if ($action.Path -and [IO.Path]::GetFileName($action.Path) -match '^pythonw?\.exe$' -and
                    $action.Arguments -match '(?i)[\\/]run_daily\.py(?:"|\s|$)') { $action.WorkingDirectory }
            }
        } catch { }
        exit 0
    """, deadline)
    for workdir in workdirs:
        yield from saved_paths(Path(workdir) / "config.local.json")
    yield from discovery_paths("(Get-Process -Name MAA,MuMuNxMain,MuMuNxService,MuMuManager "
                               "-ErrorAction SilentlyContinue).Path; exit 0", deadline)
    yield from registry_paths()
    yield from discovery_paths("""
        $ws = New-Object -ComObject WScript.Shell
        foreach ($name in 'Programs','CommonPrograms','DesktopDirectory','CommonDesktopDirectory') {
            $dir = [Environment]::GetFolderPath($name)
            if (!$dir) { continue }
            $recursive = $name -in 'Programs','CommonPrograms'
            Get-ChildItem -LiteralPath $dir -Filter *.lnk -File -Recurse:$recursive -ErrorAction SilentlyContinue |
                Where-Object BaseName -Match 'MAA|MuMu|明日方舟助手' |
                ForEach-Object { $ws.CreateShortcut($_.FullName).TargetPath }
        }
        exit 0
    """, deadline)
    yield from common_paths()


def find_installations(**requested):
    found = {}
    for kind, path in requested.items():
        if path is not None:
            if kind == "maa":
                restore_interrupted(path)
            folder = install_folder(path, kind)
            if not folder:
                files = MAA_FILES if kind == "maa" else MUMU_FILES
                raise ValueError(f"请选择含有 {'、'.join(files)} 的 {kind.upper()} 安装目录。")
            found[kind] = folder

    if len(found) < len(requested):
        for path in installation_paths():
            for kind in requested:
                if kind not in found and (folder := install_folder(path, kind)):
                    found[kind] = folder
            if len(found) == len(requested):
                break
    return found


def detect(maa=None, mumu=None):
    found = find_installations(maa=maa, mumu=mumu)
    return {"maa_dir": str(found.get("maa", "")), "mumu_dir": str(found.get("mumu", "")),
            "instances": list_instances(found["mumu"]) if "mumu" in found else []}


def mumu_install_status(mumu, deadline):
    next_scan = 0
    known = {}
    previously_empty = set()
    while time.monotonic() < deadline:
        # Reread a known CLI while its services initialize. Search for new paths
        # less often, including a custom install chosen in the vendor's wizard.
        scan = time.monotonic() >= next_scan
        paths = chain((mumu,), tuple(known), installation_paths(deadline) if scan else ())
        attempted = set()
        empty = set()
        try:
            for path in paths:
                if time.monotonic() >= deadline:
                    break
                directory = install_folder(path, "mumu")
                if not directory or directory in attempted:
                    continue
                known[directory] = None
                attempted.add(directory)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    instances = list_instances(directory, timeout=min(10, remaining))
                    if instances or directory in previously_empty:
                        yield {"mumu_dir": str(directory), "instances": instances}
                        return
                    # The vendor's installer may still be creating its first device.
                    empty.add(directory)
                except (OSError, RuntimeError, subprocess.TimeoutExpired) as exc:
                    yield str(exc)
        except OSError as exc:
            # Installation can change a registry entry or shortcut during discovery.
            yield str(exc)
        previously_empty = empty
        if scan:
            next_scan = time.monotonic() + 30
        remaining = deadline - time.monotonic()
        if remaining > 0:
            time.sleep(min(3, remaining))


def wait_mumu(mumu=None, timeout=MUMU_WAIT_SECONDS):
    if timeout <= 0:
        raise ValueError("等待秒数必须大于零。")
    deadline = time.monotonic() + timeout
    updates = Queue()

    def probe():
        try:
            for status in mumu_install_status(mumu, deadline):
                updates.put(status)
        except Exception as exc:
            updates.put(exc)
        finally:
            updates.put(None)

    # A shortcut on a disconnected drive or Windows filesystem query can block
    # outside Python's subprocess timeout. Keep the CLI deadline independent.
    progress("正在等待 MuMu 安装并读取安卓实例…")
    emit_progress("mumu", "正在等待模拟器安装完成")
    threading.Thread(target=probe, daemon=True).start()
    last_error = ""
    last_beat = time.monotonic()
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            status = updates.get(timeout=min(1, remaining))
        except Empty:
            if time.monotonic() - last_beat >= 5:
                emit_progress("mumu", "正在等待模拟器安装完成")
                last_beat = time.monotonic()
            continue
        if status is None:
            break
        if isinstance(status, Exception):
            raise status
        if isinstance(status, dict):
            return status
        last_error = status
        if time.monotonic() - last_beat >= 5:
            emit_progress("mumu", "正在等待模拟器安装完成")
            last_beat = time.monotonic()
    detail = f" 最近一次查询：{last_error}" if last_error else ""
    raise TimeoutError("等待 MuMu 安装就绪超时。请检查官方安装窗口，完成安装后再点重试。" + detail)


@contextmanager
def setup_lock(path, timeout, component):
    # Closing the file releases the Windows lock even if the setup process crashes.
    with path.open("a+b") as lock:
        try:
            with redirect_stdout(io.StringIO()):
                acquire_update_lock(lock, timeout=timeout)
        except RuntimeError as exc:
            raise RuntimeError(f"等待其他 {component} 操作超时，请稍后重试。") from exc
        yield


def mumu_setup_command(directory, *args, timeout):
    result = subprocess.run([directory / "mumu-cli.exe", *args], capture_output=True, encoding="utf-8",
                            errors="replace", timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-400:] or f"MuMu 退出码 {result.returncode}")
    raw = result.stdout.strip().lstrip("\ufeff")
    data = json.loads(raw) if raw else {}
    if not isinstance(data, dict):
        raise RuntimeError("MuMu 返回了无法识别的命令结果。")
    reports = [data, *(entry for entry in data.values() if isinstance(entry, dict))]
    if any(report.get(code) not in (None, 0, "0") for report in reports for code in ("errcode", "error_code")):
        raise RuntimeError(f"MuMu 返回错误：{str(data)[:400]}")
    return data


def creation_confirmed(reply):
    # A concurrent user action can also make an instance appear. Require the CLI
    # to acknowledge our creation of slot 0 before changing its settings.
    if any(str(key).isdecimal() for key in reply):
        reply = reply.get("0")
    if not isinstance(reply, dict) or str(reply.get("index", "0")) != "0":
        return False
    return any(str(reply.get(code)) == "0" for code in ("errcode", "error_code"))


def ensure_instance(mumu):
    directory = install_folder(mumu, "mumu")
    if not directory:
        raise ValueError("请选择同时包含 mumu-cli.exe 和 adb.exe 的 MuMu 安装目录。")
    state = STATE_DIR / "components"
    state.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(os.path.normcase(str(directory)).encode()).hexdigest()[:20]
    pending = state / f"mumu-create-{key}.pending"
    with setup_lock(pending.with_suffix(".lock"), 420, "MuMu"):
        instances = list_instances(directory)
        if instances:
            pending.unlink(missing_ok=True)
            return {"instances": instances}
        # MuMu's service may still be creating the disk after the CLI exits.
        # After a short cooldown a fresh empty list permits retrying the same slot.
        if pending.is_file():
            age = time.time() - pending.stat().st_mtime
            if 0 <= age < INSTANCE_RETRY_SECONDS:
                remaining = int(INSTANCE_RETRY_SECONDS - age) + 1
                raise RuntimeError(f"MuMu 已收到过创建请求。请先在多开管理器查看进度；"
                                   f"若仍无实例，约 {remaining} 秒后可再点重试。")
        pending.touch()
        progress("MuMu 尚无安卓实例，正在创建一台…")
        try:
            with heartbeat("mumu", "正在创建模拟器"):
                try:
                    created = mumu_setup_command(directory, "create", "-v", "0", "-n", "1", timeout=300)
                except OSError as exc:
                    # CreateProcess failed: the tool could not have sent a create request.
                    if isinstance(exc, (FileNotFoundError, PermissionError)) or getattr(exc, "winerror", 0) in (193, 216, 740):
                        pending.unlink(missing_ok=True)
                    raise
                deadline = time.monotonic() + 60
                while not (instances := list_instances(directory)):
                    if time.monotonic() >= deadline:
                        raise TimeoutError("未能及时读到新建实例。")
                    time.sleep(2)
        except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired) as exc:
            if pending.exists():
                pending.touch()
            raise RuntimeError(f"未能确认 MuMu 创建结果，请检查多开管理器后再点重试。{exc}") from exc
        pending.unlink(missing_ok=True)
        # Only configure the sole, explicitly requested new index. Another instance
        # that appeared during setup may belong to an independent user action.
        if creation_confirmed(created) and len(instances) == 1 and instances[0]["index"] == 0:
            width, height = "resolution_width.custom", "resolution_height.custom"
            try:
                mumu_setup_command(directory, "setting", "-v", "0", "-k", "resolution_mode", "-val", "custom",
                                   "-k", width, "-val", "1920", "-k", height, "-val", "1080", timeout=45)
                applied = mumu_setup_command(directory, "setting", "-v", "0", "-k", "resolution_mode",
                                             "-k", width, "-k", height, timeout=45)
                if (applied.get("resolution_mode") != "custom" or float(applied.get(width, 0)) != 1920
                        or float(applied.get(height, 0)) != 1080):
                    raise ValueError("分辨率回读不符。")
            except (OSError, ValueError, TypeError, RuntimeError, subprocess.TimeoutExpired) as exc:
                raise RuntimeError(f"MuMu 实例已创建。请在模拟器中将分辨率设为 1920×1080 后继续。{exc}") from exc
        else:
            progress("请在启动器中核对目标实例，并确认其分辨率为横屏 16:9。")
        return {"instances": instances}


def parse_resolution(data):
    if not isinstance(data, dict):
        return 0, 0, ""
    mode = str(data.get("resolution_mode") or "").strip()
    if mode == "custom":
        try:
            w = int(float(data.get("resolution_width.custom", 0)))
            h = int(float(data.get("resolution_height.custom", 0)))
            return w, h, mode
        except (TypeError, ValueError):
            return 0, 0, mode
    match = re.search(r"(\d{3,4})\s*[xX×]\s*(\d{3,4})", mode)
    if match:
        return int(match.group(1)), int(match.group(2)), mode
    try:
        w = int(float(data.get("resolution_width.custom", 0)))
        h = int(float(data.get("resolution_height.custom", 0)))
        if w > 0 and h > 0:
            return w, h, mode
    except (TypeError, ValueError):
        pass
    return 0, 0, mode


def check_resolution(mumu, instance):
    directory = install_folder(mumu, "mumu")
    if not directory:
        raise ValueError("请选择同时包含 mumu-cli.exe 和 adb.exe 的 MuMu 安装目录。")
    inst = str(instance).strip()
    if not re.fullmatch(r"0|[1-9][0-9]*", inst):
        raise ValueError("无效的模拟器编号。")
    data = mumu_setup_command(
        directory, "setting", "-v", inst,
        "-k", "resolution_mode", "-k", "resolution_width.custom", "-k", "resolution_height.custom",
        timeout=45,
    )
    width, height, mode = parse_resolution(data)
    return {"ok": (width == 1920 and height == 1080), "width": width, "height": height, "mode": mode}


def fix_resolution(mumu, instance):
    directory = install_folder(mumu, "mumu")
    if not directory:
        raise ValueError("请选择同时包含 mumu-cli.exe 和 adb.exe 的 MuMu 安装目录。")
    inst = str(instance).strip()
    if not re.fullmatch(r"0|[1-9][0-9]*", inst):
        raise ValueError("无效的模拟器编号。")
    width_key, height_key = "resolution_width.custom", "resolution_height.custom"
    emit_progress("mumu", "正在将模拟器分辨率调整为 1920×1080")
    mumu_setup_command(
        directory, "setting", "-v", inst,
        "-k", "resolution_mode", "-val", "custom",
        "-k", width_key, "-val", "1920",
        "-k", height_key, "-val", "1080",
        timeout=45,
    )
    applied = mumu_setup_command(
        directory, "setting", "-v", inst,
        "-k", "resolution_mode", "-k", width_key, "-k", height_key,
        timeout=45,
    )
    w, h, mode = parse_resolution(applied)
    if mode != "custom" or w != 1920 or h != 1080:
        raise RuntimeError("未能确认模拟器分辨率已修改为 1920×1080。")
    restarted = False
    try:
        info = mumu_setup_command(directory, "info", "-v", inst, timeout=30)
        entry = info.get(inst) if isinstance(info, dict) and inst in info else info
        if isinstance(entry, dict) and (entry.get("is_process_started") or entry.get("is_android_started")):
            emit_progress("mumu", "正在重启模拟器使新分辨率生效")
            mumu_setup_command(directory, "control", "-v", inst, "restart", timeout=90)
            restarted = True
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        # Resolution is saved; next launch will also pick it up.
        pass
    return {"ok": True, "width": 1920, "height": 1080, "restarted": restarted}


def check_destination(dest):
    if not dest.is_absolute() or dest == dest.parent:
        raise ValueError("请选择绝对路径下的专用 MAA 文件夹。")
    try:
        info = dest.lstat()
    except FileNotFoundError:
        return False
    if (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not dest.is_dir() or next(dest.iterdir(), None) is not None):
        raise ValueError("安装目标必须是空目录或尚未创建的目录，已有文件将保留。")
    return True


def is_managed_maa(folder):
    try:
        return os.path.normcase(str(Path(folder).resolve())) == os.path.normcase(str(MANAGED_MAA.resolve()))
    except OSError:
        return False


def installed_maa_version(folder):
    try:
        return core_version(folder)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def ensure_maa(maa=None, report=None):
    """Reuse a usable MAA. A missing or too-old one gets MAD's own copy; the player's copy is never changed."""
    report = report or (lambda state, note: None)
    found = find_installations(maa=maa)
    existing, version = found.get("maa"), None
    if existing is not None:
        if is_managed_maa(existing):
            # MAD's own copy: the daily updater keeps it current.
            return {"maa_dir": str(existing), "source": "managed"}
        version = installed_maa_version(existing)
        if version_usable(version):
            report("ok", f"已找到 {existing}，版本能用，直接用它")
            return {"maa_dir": str(existing), "source": "existing", "version": version}
        report("busy", f"{existing} 版本太旧，正在另下载一份新的")
    else:
        report("busy", "没找到，正在下载")
    result = download_maa(MANAGED_MAA, reuse_existing=True)
    if existing is not None:
        report("ok", f"新版已装好，放在 MAD 自己的目录里；{existing} 没动")
        return dict(result, source="managed", old_dir=str(existing), old_version=version or "")
    report("ok", "已装好，放在 MAD 自己的目录里")
    return dict(result, source="managed")


def start_installer(path):
    os.startfile(path)  # The vendor's wizard needs the desktop, not a hidden console.


def prepare():
    """First-run check: MAA, MuMu and the game run side by side.

    The game APK is only fetched when MuMu itself is missing (nothing to pick yet), and
    starts the moment the MuMu installer has downloaded. With an existing MuMu the player
    first picks an instance; installing into it is a separate step.
    """
    results, errors = {}, {}
    mumu_known, installer_ready, stop = threading.Event(), threading.Event(), threading.Event()
    need_apk = threading.Event()

    def row(name):
        return lambda state, note, pct=None: emit_setup_row(name, state, note, pct=pct)

    def maa_job():
        report = row("maa")
        report("busy", "正在找电脑上有没有 MAA…")
        results["maa"] = ensure_maa(report=report)

    def mumu_job():
        report = row("mumu")
        report("busy", "正在查注册表…")
        found = find_installations(mumu=None)
        if "mumu" in found:
            mumu_known.set()
            instances = list_instances(found["mumu"])
            if not instances:
                instances = ensure_instance(str(found["mumu"]))["instances"]
            results["mumu"] = {"mumu_dir": str(found["mumu"]), "instances": instances}
            report("ok", f"已找到 MuMu · 里面有 {len(instances)} 个模拟器")
            return
        need_apk.set()
        mumu_known.set()
        report("busy", "没找到，正在下载安装包")
        installer = download_mumu()["installer"]
        installer_ready.set()
        report("user", "安装包已下载，请在弹出的窗口里完成安装")
        start_installer(installer)
        installed = wait_mumu()
        if not installed["instances"]:
            installed = dict(installed, **ensure_instance(installed["mumu_dir"]))
        results["mumu"] = installed
        report("ok", "已装好 MuMu")

    def game_job():
        report = row("game")
        mumu_known.wait()
        if stop.is_set():
            report("wait", "等待中")
            return
        if not need_apk.is_set():
            report("wait", "等你选好用哪个模拟器")
            return
        report("wait", "等 MuMu 安装包下完就开始下载")
        while not installer_ready.wait(0.5):
            if stop.is_set():
                report("wait", "等待中")
                return
        report("busy", "正在从鹰角官网下载安装包")
        results["apk"] = str(download_latest_apk(STATE_DIR / "downloads"))
        report("wait", "安装包已下载，等 MuMu 装好")

    def guarded(name, job):
        try:
            job()
        except Exception as exc:  # Each row reports its own failure; the others keep going.
            errors[name] = str(exc) or type(exc).__name__
            emit_setup_row(name, "fail", errors[name])
            if name == "mumu":
                stop.set()
                mumu_known.set()

    workers = [threading.Thread(target=guarded, args=(name, job), daemon=True)
               for name, job in (("maa", maa_job), ("mumu", mumu_job), ("game", game_job))]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    if errors:
        names = {"maa": "MAA", "mumu": "MuMu", "game": "游戏安装包"}
        raise RuntimeError("；".join(f"{names[k]}：{v}" for k, v in errors.items()))
    maa, mumu = results["maa"], results["mumu"]
    return dict(maa_dir=maa["maa_dir"], maa_source=maa["source"], maa_old_dir=maa.get("old_dir", ""),
                mumu_dir=mumu["mumu_dir"], instances=mumu["instances"], mumu_installed=need_apk.is_set(),
                apk=results.get("apk", ""))


def download_maa(destination, *, reuse_existing=False):
    dest = Path(destination).expanduser()
    # Use the same per-installation lock as maa_update to protect the rename and
    # let another setup process reuse a completed managed install.
    key = hashlib.sha256(os.path.normcase(str(dest.resolve())).encode()).hexdigest()[:20]
    lock_path = Path(tempfile.gettempdir()) / f"maa-daily-update-{key}.lock"
    with setup_lock(lock_path, 2100, "MAA"):
        if reuse_existing and (installed := install_folder(dest, "maa")):
            return {"maa_dir": str(installed)}
        return install_maa_archive(dest)


def install_maa_archive(dest):
    check_destination(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    progress("正在查询 MAA 官方稳定版…")
    emit_progress("maa", "正在查询 MAA 最新版本")
    tag, asset = release_info()
    progress(f"正在准备并校验 {tag} 安装包（{asset['size'] // (1024 * 1024)} MiB）…")
    archive = release_zip(asset)
    with tempfile.TemporaryDirectory(prefix=".maa-setup-", dir=dest.parent) as workspace:
        staged = Path(workspace) / "MAA"
        progress("正在解压并验证 MaaCore 和 Python 接口…")
        with heartbeat("maa", "正在解压并准备 MAA"):
            extract(archive, staged)
            if not install_folder(staged, "maa") or core_version(staged) != tag:
                raise RuntimeError("MAA 安装包未通过目录结构或 MaaCore 版本验证。")
        was_empty = check_destination(dest)
        if was_empty:
            dest.rmdir()  # Only succeeds if still empty.
        try:
            staged.rename(dest)  # Windows rejects an existing destination, including a racing install.
        except OSError:
            if was_empty and not dest.exists():
                dest.mkdir(exist_ok=True)
            raise
    return {"maa_dir": str(dest.resolve())}


def check_netease_url(url):
    parts = urlsplit(url)
    host = parts.hostname or ""
    if (parts.scheme != "https" or parts.username or parts.password or parts.port not in (None, 443)
            or not (host == "mumu.nie.netease.com" or host.endswith(".gdl.netease.com"))):
        raise ValueError("MuMu 下载跳转到了未经确认的地址，已停止下载。")


class NeteaseRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        check_netease_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def verify_mumu_signature(exe):
    result = json.loads(powershell("""
        $ErrorActionPreference = 'Stop'
        $sig = Get-AuthenticodeSignature -LiteralPath $env:MAA_SETUP_SIGNED_FILE
        $publisher = if ($sig.SignerCertificate) { $sig.SignerCertificate.GetNameInfo('SimpleName',$false) }
        @{ status = $sig.Status.ToString(); publisher = $publisher } | ConvertTo-Json -Compress
    """, env=dict(os.environ, MAA_SETUP_SIGNED_FILE=str(exe)), timeout=90))
    if result["status"] != "Valid" or result["publisher"] != MUMU_PUBLISHER:
        raise RuntimeError(f"MuMu 安装器签名未通过验证（{result['status']} / {result['publisher']}）。")


def download_mumu(cache=None):
    cache = Path(cache or STATE_DIR / "downloads" / "mumu")
    cache.mkdir(parents=True, exist_ok=True)
    progress("正在下载网易 MuMu 简体中文 Windows 安装器…")
    emit_progress("mumu", "正在下载模拟器安装包", done=0, unit="MB")
    request = Request(MUMU_DOWNLOAD, headers={"User-Agent": "MaaAutomatesDailies/1 (Windows x64)"})
    opener = build_opener(NeteaseRedirects())
    with tempfile.TemporaryDirectory(prefix=".mumu-setup-", dir=cache) as temp:
        exe = Path(temp) / "MuMu-setup.exe"
        digest = hashlib.sha256()
        with opener.open(request, timeout=60) as response, exe.open("wb") as dest:
            check_netease_url(response.geturl())
            size = int(response.headers.get("Content-Length") or 0)
            total_mb = round(size / (1024 * 1024)) if size > 0 else None
            first = response.read(2)
            if first != b"MZ":
                raise ValueError("网易返回的文件不是 Windows 安装器。")
            digest.update(first)
            dest.write(first)
            emit_progress("mumu", "正在下载模拟器安装包", done=0, total=total_mb, unit="MB")
            last_report = time.monotonic()
            last_gui = last_report
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                dest.write(chunk)
                now = time.monotonic()
                done_mb = dest.tell() // (1024 * 1024)
                if now - last_gui >= 2:
                    emit_progress("mumu", "正在下载模拟器安装包", done=done_mb, total=total_mb, unit="MB")
                    last_gui = now
                if now - last_report > 3:
                    progress(f"已下载 {done_mb} MiB…")
                    last_report = now
        if size and exe.stat().st_size != size:
            raise RuntimeError("MuMu 安装器下载不完整，请重试。")
        done_mb = exe.stat().st_size // (1024 * 1024)
        emit_progress("mumu", "正在下载模拟器安装包", done=done_mb, total=total_mb, unit="MB")
        progress("正在验证 Windows 数字签名和网易发布者…")
        emit_progress("mumu", "正在校验模拟器安装包")
        verify_mumu_signature(exe)
        final = cache / f"MuMu-Setup-{digest.hexdigest()[:16]}.exe"
        if final.exists():
            # An open installer cannot be replaced on Windows. Reuse an identical copy.
            existing_hash = hashlib.sha256()
            with final.open("rb") as existing:
                for block in iter(lambda: existing.read(1024 * 1024), b""):
                    existing_hash.update(block)
            if existing_hash.digest() == digest.digest():
                return {"installer": str(final.resolve())}
        os.replace(exe, final)
    return {"installer": str(final.resolve())}


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    locate = commands.add_parser("detect")
    locate.add_argument("--maa")
    locate.add_argument("--mumu")
    maa = commands.add_parser("download-maa")
    maa.add_argument("--dest", required=True)
    managed = commands.add_parser("ensure-maa")
    managed.add_argument("--maa", help="已选择的 MAA 安装目录")
    instance = commands.add_parser("ensure-instance")
    instance.add_argument("--mumu", required=True)
    chk_res = commands.add_parser("check-resolution")
    chk_res.add_argument("--mumu", required=True)
    chk_res.add_argument("--instance", required=True)
    fix_res = commands.add_parser("fix-resolution")
    fix_res.add_argument("--mumu", required=True)
    fix_res.add_argument("--instance", required=True)
    wait = commands.add_parser("wait-mumu")
    wait.add_argument("--mumu", help="优先检查的 MuMu 安装目录")
    wait.add_argument("--timeout", type=int, default=MUMU_WAIT_SECONDS, help="最长等待秒数")
    commands.add_parser("download-mumu")
    commands.add_parser("prepare")
    args = parser.parse_args()
    try:
        if args.command == "detect":
            result = detect(args.maa, args.mumu)
        elif args.command == "ensure-maa":
            result = ensure_maa(args.maa)
        elif args.command == "ensure-instance":
            result = ensure_instance(args.mumu)
        elif args.command == "check-resolution":
            result = check_resolution(args.mumu, args.instance)
        elif args.command == "fix-resolution":
            result = fix_resolution(args.mumu, args.instance)
        elif args.command == "wait-mumu":
            result = wait_mumu(args.mumu, args.timeout)
        elif args.command == "prepare":
            result = prepare()
        elif args.command == "download-maa":
            result = download_maa(args.dest)
        else:
            result = download_mumu()
    except Exception as exc:
        print(json.dumps({"error": str(exc) or type(exc).__name__}, ensure_ascii=False), flush=True)
        return 1
    except KeyboardInterrupt:
        print(json.dumps({"error": "操作已取消。"}, ensure_ascii=False), flush=True)
        return 130
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
