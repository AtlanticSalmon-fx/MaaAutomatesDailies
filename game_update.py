"""Check and update the installed Hypergryph Android client on one ADB device."""

import argparse
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from mad_progress import emit_progress, heartbeat


PACKAGE = "com.hypergryph.arknights"
VERSION_URL = "https://ak-conf.hypergryph.com/config/prod/official/Android/version"
# This spelling is the Android link on https://ak.hypergryph.com/download.
APK_URL = "https://ak.hypergryph.com/downloads/android_lastest"
LOG = logging.getLogger(__name__)


class ResourceDownloadInProgress(RuntimeError):
    """The running game can finish this update without being restarted."""


def adb_command(adb, serial, *args, timeout=45):
    result = subprocess.run(
        [str(adb), "-s", serial, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        raise RuntimeError(f"ADB failed ({result.returncode}): {result.stdout.strip()[-1000:]}")
    return result.stdout


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,4}", value):
        raise ValueError(f"Unrecognized Arknights client version: {value!r}")
    return tuple(int(part) for part in value.split("."))


def installed_version(adb, serial):
    # An empty package listing is a normal first install. A broken ADB
    # connection or an unreadable version must still stop the run.
    lines = adb_command(adb, serial, "shell", "pm", "list", "packages", PACKAGE).splitlines()
    packages = [line.strip() for line in lines if line.strip()]
    if any(not entry.startswith("package:") for entry in packages):
        raise RuntimeError("Android could not list the installed Arknights packages.")
    if f"package:{PACKAGE}" not in packages:
        return None
    output = adb_command(adb, serial, "shell", "dumpsys", "package", PACKAGE)
    match = re.search(r"^\s*versionName=(\S+)\s*$", output, re.MULTILINE)
    if not match:
        raise RuntimeError(f"Could not read the installed version of {PACKAGE} on {serial}.")
    version_tuple(match[1])
    return match[1]


def latest_version():
    request = Request(VERSION_URL, headers={"Cache-Control": "no-cache"})
    with urlopen(request, timeout=30) as response:
        data = json.load(response)
    latest = data["clientVersion"]
    version_tuple(latest)
    resources = data.get("resVersion")
    if not isinstance(resources, str) or not resources.strip():
        raise RuntimeError("The live server did not publish a resource version.")
    return latest, resources


def verify_resources(adb, serial, expected):
    """Check the game's active resource manifest after MAA has reached the home screen."""
    path = f"/sdcard/Android/data/{PACKAGE}/files/Bundles/hot_update_list.json"
    prefix = adb_command(adb, serial, "shell", "head", "-c", "4096", path)
    version = re.search(r'"versionId"\s*:\s*"([^"]+)"', prefix)
    if version:
        active = version[1]
    else:
        # Manifest key order can change between releases.
        try:
            active = json.loads(adb_command(adb, serial, "shell", "cat", path))["versionId"]
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError("Cannot read the version in the active Arknights resource manifest.") from exc
    if active != expected:
        raise RuntimeError(f"Active game resource version {active}, expected {expected}.")

    # The client publishes hot_update_list.json before it finishes transferring the
    # bundles. Its download queue contains file_<version> until this job completes.
    queue = f"/sdcard/Android/data/{PACKAGE}/files/HGGameUpdate/HGDownload/index.json"
    raw = adb_command(adb, serial, "shell", f"if [ -f {queue} ]; then cat {queue}; fi").strip()
    if raw:
        try:
            pending = json.loads(raw)
            if any(job.get("versionId") == f"file_{expected}" for job in pending):
                raise ResourceDownloadInProgress(f"Arknights is still downloading resources for {expected}.")
        except (ValueError, TypeError, AttributeError) as exc:
            raise RuntimeError("Cannot read the Arknights resource download queue.") from exc
    return active


def download_apk(destination):
    with urlopen(APK_URL, timeout=90) as response:
        url = urlsplit(response.geturl())
        host = url.hostname or ""
        if url.scheme != "https" or not any(
            host == domain or host.endswith("." + domain) for domain in ("hypergryph.com", "hycdn.cn")
        ):
            raise RuntimeError(f"Unexpected APK download origin: {host}")
        length = int(response.headers.get("Content-Length") or 0)
        if length and shutil.disk_usage(destination.parent).free < length:
            raise RuntimeError(f"Not enough space for the game APK ({length:,} bytes).")
        total_mb = round(length / 1024**2) if length > 0 else None
        LOG.info("正在从鹰角官网下载明日方舟官服 APK%s。", f"（{length / 1024**2:.0f} MiB）" if length else "")
        emit_progress("game", "正在下载游戏", done=0, total=total_mb, unit="MB", persist=True)
        with destination.open("wb") as out:
            prefix = response.read(4)
            if prefix != b"PK\x03\x04":
                raise RuntimeError("The official game download did not return an APK.")
            out.write(prefix)
            next_report = 128 * 1024**2
            last_gui = time.monotonic()
            while chunk := response.read(1024 * 1024):
                out.write(chunk)
                now = time.monotonic()
                if now - last_gui >= 2:
                    emit_progress("game", "正在下载游戏", done=out.tell() // 1024**2, total=total_mb,
                                  unit="MB", persist=True)
                    last_gui = now
                if out.tell() >= next_report:
                    LOG.info("APK 已下载 %d MiB。", out.tell() // 1024**2)
                    next_report += 128 * 1024**2
        if length and destination.stat().st_size != length:
            raise RuntimeError("Game APK download was incomplete.")
        emit_progress("game", "正在下载游戏", done=destination.stat().st_size // 1024**2,
                      total=total_mb, unit="MB", persist=True)


def download_latest_apk(folder):
    """Fetch the official APK ahead of time (first run, before an instance exists)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    final = folder / "arknights-latest.apk"
    partial = folder / "arknights-latest.apk.part"
    try:
        download_apk(partial)
        partial.replace(final)
    finally:
        partial.unlink(missing_ok=True)
    return final


def ensure_game(adb, serial, *, check_only=False, work_dir=None, apk=None):
    """Return the client status. The subsequent MAA StartUp task handles resource downloads."""
    emit_progress("game", "正在检查游戏版本", persist=True)
    installed = installed_version(adb, serial)
    latest, resources = latest_version()
    result = {"installed": installed, "latest": latest, "resource_version": resources}
    if installed is not None and version_tuple(installed) == version_tuple(latest):
        return dict(result, action="current")
    if installed is not None and version_tuple(installed) > version_tuple(latest):
        raise RuntimeError(f"Installed client {installed} is ahead of live server {latest}.")
    if check_only:
        return dict(result, action="install_required" if installed is None else "update_required")

    if work_dir:
        Path(work_dir).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="arknights-", dir=work_dir) as temp:
        if apk is None or not Path(apk).is_file():
            apk = Path(temp) / "arknights.apk"
            download_apk(apk)
        LOG.info("正在把官服客户端安装到所选 MuMu 实例。")
        # Android enforces the package name and, on upgrades, signature continuity.
        with heartbeat("game", "正在安装游戏到模拟器", persist=True):
            output = adb_command(
                adb, serial, "install", "--no-incremental", "-r", "--pkg", PACKAGE, str(apk), timeout=1200
            )
        if "Success" not in output.splitlines():
            raise RuntimeError(f"Android did not confirm the update: {output.strip()[-1000:]}")
    verified = installed_version(adb, serial)
    if verified is None or version_tuple(verified) != version_tuple(latest):
        # A package kept from first-run setup is out of date: a retry must download a new one.
        Path(apk).unlink(missing_ok=True)
        raise RuntimeError(f"Installed {verified} but the live server requires {latest}.")
    return dict(result, action="installed" if installed is None else "updated", previous=installed,
                installed=verified)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adb", required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--check-only", action="store_true")
    parser.add_argument("--verify-resources", action="store_true",
                        help="Also verify the active resources after the game has finished its update.")
    parser.add_argument("--work-dir", type=Path)
    args = parser.parse_args()
    try:
        result = ensure_game(args.adb, args.serial, check_only=args.check_only, work_dir=args.work_dir)
        if args.verify_resources:
            result["active_resource_version"] = verify_resources(args.adb, args.serial, result["resource_version"])
    except Exception as exc:
        print(f"Arknights client update failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
