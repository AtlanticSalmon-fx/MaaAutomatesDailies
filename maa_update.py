"""Update the Windows MAA installation used for the daily run."""

import argparse
import contextlib
from html.parser import HTMLParser
from http.client import HTTPException
import csv
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from xml.etree import ElementTree
from zipfile import ZipFile

from maa_config import STATE_DIR, load_config
from mad_progress import emit_progress, heartbeat
from mirror_manifest import fetch_verified_manifest, is_fresh, is_trusted_mirror_url


CACHE = STATE_DIR / "downloads"
GITHUB = "https://api.github.com/repos/MaaAssistantArknights"
PATCH = "https://api.maa.plus/MaaAssistantArknights/api/resource/tasks.json"
VERSION_PATTERN = r"v(\d+)\.(\d+)\.(\d+)"
# An existing MAA older than this is left alone; MAD installs its own copy instead.
MIN_MAA_VERSION = "v5.0.0"


def version_key(tag):
    match = re.match(VERSION_PATTERN, str(tag or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def version_usable(tag):
    key = version_key(tag)
    return key is not None and key >= version_key(MIN_MAA_VERSION)


def remote(url):
    for attempt in range(3):
        try:
            with urlopen(Request(url, headers={"User-Agent": "MAA-Daily/1"}), timeout=40) as reply:
                return reply.read()
        except HTTPError as exc:
            if exc.code < 500 or attempt == 2:
                raise
            time.sleep(2 ** attempt)
        except (OSError, HTTPException):
            if attempt == 2:
                raise
            time.sleep(2 ** attempt)


class AssetDigest(HTMLParser):
    def __init__(self, name):
        super().__init__()
        self.label = "Copy to clipboard digest for " + name
        self.digest = None

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if tag == "clipboard-copy" and data.get("aria-label") == self.label:
            self.digest = data.get("value")


def newest_answer(payload, from_mirror, from_github):
    """The mirror's answer while its manifest is recent; otherwise GitHub's, or the old one if GitHub fails."""
    answer = from_mirror(payload) if payload else None
    if answer is None:
        return from_github()
    if is_fresh(payload):
        return answer
    try:
        return from_github()
    except Exception as exc:
        print(f"The mirror is out of date and GitHub did not answer ({exc}); using the mirror.", flush=True)
        return answer


def release_info():
    return newest_answer(fetch_verified_manifest(), release_from_mirror, release_from_github)


def release_from_mirror(payload):
    if isinstance(payload.get("maa"), dict):
        m = payload["maa"]
        tag = m.get("tag")
        name = m.get("name")
        url = m.get("url")
        size = m.get("size")
        sha = m.get("sha256")
        if (isinstance(tag, str) and re.fullmatch(VERSION_PATTERN, tag)
                and name == f"MAA-{tag}-win-x64.zip"
                and is_trusted_mirror_url(url)
                and type(size) is int and size > 0
                and isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{64}", sha)):
            return tag, {
                "name": name,
                "browser_download_url": url,
                "fallback_url": f"https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/download/{tag}/{name}",
                "size": size,
                "digest": "sha256:" + sha,
            }
    return None


def release_from_github():
    try:
        release = json.loads(remote(f"{GITHUB}/MaaAssistantArknights/releases/latest"))
    except HTTPError as exc:
        if exc.code not in (403, 429):
            raise
        release = json.loads(remote("https://api.maa.plus/MaaAssistantArknights/api/version/stable.json"))["details"]
    tag = release["tag_name"]
    if release["draft"] or release["prerelease"] or not re.fullmatch(VERSION_PATTERN, tag):
        raise ValueError(f"Invalid official stable release: {tag}")
    name = f"MAA-{tag}-win-x64.zip"
    url = f"https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/download/{tag}/{name}"
    asset = next(i for i in release["assets"] if i["name"] == name and i["browser_download_url"] == url)
    if not asset.get("digest"):
        parser = AssetDigest(name)
        parser.feed(remote(f"https://github.com/MaaAssistantArknights/MaaAssistantArknights/releases/expanded_assets/{tag}").decode())
        asset["digest"] = parser.digest
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", asset.get("digest") or ""):
        raise ValueError(f"Missing GitHub SHA-256 for {name}")
    return tag, asset


def official_patch(install=None):
    """MAA's task patch. It has a single source, so without it keep the one this MAA already uses."""
    try:
        patch = remote(PATCH)
        if not isinstance(json.loads(patch), dict):
            raise ValueError("Invalid official task patch")
        return patch
    except (OSError, HTTPException, ValueError) as exc:
        current = next((p for p in patch_files(install) if p.is_file()), None) if install else None
        if current is None:
            raise
        print(f"Keeping the current task patch: {exc}", flush=True)
        return current.read_bytes()


def official_resources(install=None):
    commit, timestamp = newest_answer(fetch_verified_manifest(), resources_from_mirror, resources_from_github)
    return commit, timestamp, official_patch(install)


def resources_from_mirror(payload):
    if isinstance(payload.get("maa_resource"), dict):
        res = payload["maa_resource"]
        commit = res.get("commit")
        timestamp = res.get("last_updated")
        if (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)
                and isinstance(timestamp, str)
                and re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}", timestamp)):
            return commit, timestamp
    return None


def resources_from_github():
    try:
        commit = json.loads(remote(f"{GITHUB}/MaaResource/commits/main"))["sha"]
    except HTTPError as exc:
        if exc.code not in (403, 429):
            raise
        feed = ElementTree.fromstring(remote("https://github.com/MaaAssistantArknights/MaaResource/commits/main.atom"))
        entry = feed.findtext("{*}entry/{*}id") or ""
        commit = entry.removeprefix("tag:github.com,2008:Grit::Commit/")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("Invalid MaaResource revision")
    url = f"https://raw.githubusercontent.com/MaaAssistantArknights/MaaResource/{commit}/resource/version.json"
    metadata = json.loads(remote(url))
    timestamp = metadata["last_updated"]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}", timestamp):
        raise ValueError(f"Invalid MaaResource timestamp: {timestamp}")
    return commit, timestamp


def fetch_file(url, dest, *, step=None, label=None, total_bytes=0):
    dest = Path(dest)
    stop = threading.Event()
    watcher = None
    if step and label:
        total_mb = round(total_bytes / (1024 * 1024)) if total_bytes > 0 else None
        emit_progress(step, label, done=0, total=total_mb, unit="MB")

        def watch():
            while not stop.wait(2.0):
                try:
                    done_mb = dest.stat().st_size // (1024 * 1024)
                except OSError:
                    done_mb = 0
                emit_progress(step, label, done=done_mb, total=total_mb, unit="MB")

        watcher = threading.Thread(target=watch, daemon=True)
        watcher.start()
    try:
        subprocess.run(
            ["curl.exe", "--fail", "--silent", "--show-error", "--location",
             "--retry", "2", "--connect-timeout", "20", "--max-time", "600",
             "--proto", "=https", "--proto-redir", "=https", "--output", str(dest), url],
            check=True, timeout=1850,
        )
    finally:
        stop.set()
        if watcher is not None:
            watcher.join(timeout=1.0)
        if step and label:
            try:
                done_mb = dest.stat().st_size // (1024 * 1024)
            except OSError:
                done_mb = 0
            total_mb = round(total_bytes / (1024 * 1024)) if total_bytes > 0 else None
            emit_progress(step, label, done=done_mb, total=total_mb, unit="MB")


def release_zip(asset):
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / asset["name"]

    def matches(file):
        if not file.is_file() or file.stat().st_size != asset["size"]:
            return False
        digest = hashlib.sha256()
        with file.open("rb") as source:
            for data in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(data)
        return "sha256:" + digest.hexdigest() == asset["digest"]

    if not matches(path):
        urls = [asset["browser_download_url"]]
        if asset.get("fallback_url") and asset["fallback_url"] != urls[0]:
            urls.append(asset["fallback_url"])
        last_error = None
        for download_url in urls:
            try:
                with tempfile.TemporaryDirectory(dir=CACHE, prefix="maa-") as temp:
                    download = Path(temp) / path.name
                    fetch_file(download_url, download,
                               step="maa", label="正在下载 MAA", total_bytes=int(asset.get("size") or 0))
                    if not matches(download):
                        raise ValueError("MAA release failed size or SHA-256 verification")
                    os.replace(download, path)
                    last_error = None
                    break
            except Exception as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        for old in CACHE.glob("MAA-v*-win-x64.zip"):  # About 300 MB each.
            if old != path:
                with contextlib.suppress(OSError):
                    old.unlink()
    return path


def extract(archive, destination, prefix=""):
    with ZipFile(archive) as z:
        for member in z.infolist():
            if member.is_dir() or not member.filename.startswith(prefix):
                continue
            relative = PurePosixPath(member.filename[len(prefix):])
            if (relative.is_absolute() or ".." in relative.parts or "\\" in member.filename
                    or ":" in member.filename or not relative.parts):
                raise ValueError(f"Invalid archive path: {member.filename}")
            target = destination.joinpath(*relative.parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(member) as source, target.open("wb") as sink:
                shutil.copyfileobj(source, sink, length=1024 * 1024)


def core_version(directory):
    code = (
        "import ctypes,os; dll_dir=os.add_dll_directory(os.getcwd()); "
        "dll=ctypes.WinDLL(os.path.abspath('MaaCore.dll')); "
        "dll.AsstGetVersion.restype=ctypes.c_char_p; print(dll.AsstGetVersion().decode())"
    )
    return subprocess.check_output(
        [sys.executable, "-I", "-c", code], cwd=directory, timeout=45, text=True
    ).strip().split("+")[0]


def resource_version(directory):
    return json.loads((directory / "version.json").read_text(encoding="utf-8-sig"))["last_updated"]


def validate_resources(library, base, hotfix, work):
    # The child must exit before Windows will permit the installation rename.
    code = """
import ctypes, os, sys
dll_dir = os.add_dll_directory(os.getcwd())
core = ctypes.WinDLL(os.path.abspath("MaaCore.dll"))
for function in (core.AsstSetUserDir, core.AsstLoadResource):
    function.argtypes = [ctypes.c_char_p]
    function.restype = ctypes.c_bool
logs, base, hotfix = [arg.encode("utf-8") for arg in sys.argv[1:]]
if not (core.AsstSetUserDir(logs) and core.AsstLoadResource(base) and core.AsstLoadResource(hotfix)):
    raise SystemExit("MaaCore could not load the proposed resources and task patch")
"""
    subprocess.run([sys.executable, "-I", "-c", code, str(work), str(base), str(hotfix)],
                   cwd=library, timeout=180, check=True)


def ensure_idle():
    # A Python/CLI host of MaaCore can be active even when the GUI is closed.
    tasks = subprocess.check_output(
        ["tasklist.exe", "/m", "MaaCore.dll", "/fo", "csv", "/nh"],
        timeout=60, encoding="oem", errors="replace", creationflags=subprocess.CREATE_NO_WINDOW,
    )
    active = [r[0] for r in csv.reader(io.StringIO(tasks)) if len(r) >= 3 and r[1].isdigit()]
    names = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         "(Get-Process -Name MAA,MAA.Updater -ErrorAction SilentlyContinue).Id; exit 0"],
        timeout=30, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
    ).strip()
    if active or names:
        raise RuntimeError("MAA is already running. Update deferred until it is idle.")


def patch_files(install):
    return [install / "cache/resource/tasks.json", install / "cache/resource/tasks/tasks.json"]


def save_patch(install, patch):
    for target in patch_files(install):
        if target.is_file() and target.read_bytes() == patch:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as temp:
            temp.write(patch)
        os.replace(temp.name, target)


def apply_resources(stage, work, revision, expected):
    if resource_version(stage) >= expected:
        return
    archive = work / "resource.zip"
    downloaded = False
    payload = fetch_verified_manifest()
    if payload and isinstance(payload.get("maa_resource"), dict):
        res = payload["maa_resource"]
        if (res.get("commit") == revision and is_trusted_mirror_url(res.get("url"))
                and isinstance(res.get("sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", res["sha256"])):
            try:
                fetch_file(res["url"], archive, step="maa", label="正在下载 MAA 资源",
                           total_bytes=int(res.get("size") or 0))
                digest = hashlib.sha256(archive.read_bytes()).hexdigest()
                if digest == res["sha256"]:
                    downloaded = True
            except Exception:
                archive.unlink(missing_ok=True)
    if not downloaded:
        fetch_file(f"https://codeload.github.com/MaaAssistantArknights/MaaResource/zip/{revision}", archive,
                   step="maa", label="正在下载 MAA 资源")
    with heartbeat("maa", "正在解压 MAA 资源"):
        extract(archive, stage, f"MaaResource-{revision}/resource/")
    if resource_version(stage) != expected:
        raise ValueError("MaaResource archive did not match the requested revision")


def clean_leftovers(folder, *patterns, age=24 * 3600):
    """Remove work folders of runs that were stopped or lost power. Only our own names, only old ones."""
    for pattern in patterns:
        for path in Path(folder).glob(pattern):
            with contextlib.suppress(OSError):
                if path.is_dir() and not path.is_symlink() and time.time() - path.stat().st_mtime > age:
                    shutil.rmtree(path, ignore_errors=True)


def rollback_folder(install):
    return install.parent / f".{install.name}.maa-daily-backup"


@contextlib.contextmanager
def update_lock(install):
    # File locking releases automatically when a scheduled or interactive runner exits.
    key = hashlib.sha256(os.path.normcase(str(install)).encode()).hexdigest()[:20]
    with (Path(tempfile.gettempdir()) / f"maa-daily-update-{key}.lock").open("a+b") as lock:
        acquire_update_lock(lock)
        yield


def restore_interrupted(install):
    """Put back an MAA folder that a power cut left renamed in the middle of an update."""
    install = Path(install)
    backup = rollback_folder(install) / "installation"
    if not install.exists() and backup.is_dir():
        with update_lock(install):
            restore_if_needed(install, backup)


def restore_if_needed(live, backup):
    if not live.exists() and backup.is_dir():
        print(f"Restoring interrupted MAA update: {live}", flush=True)
        backup.rename(live)


def acquire_update_lock(lock, timeout=120):
    import msvcrt

    deadline = time.monotonic() + timeout
    printed = False
    while True:
        try:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except PermissionError as error:
            if time.monotonic() >= deadline:
                raise RuntimeError("Another MAA update or version check is still running.") from error
            if not printed:
                print("Waiting for another MAA update or version check to finish...", flush=True)
                printed = True
            time.sleep(1)


def promote(live, stage, backup):
    ensure_idle()
    # Keep the last complete installation/resource directory. A power loss between
    # the two renames is recovered by restore_if_needed before the next run.
    if backup.resolve() != backup or stage.resolve() != stage or live.resolve() != live:
        raise ValueError("Refusing to move an MAA installation through a redirected path")
    backup.parent.mkdir(parents=True, exist_ok=True)
    if backup.exists():
        shutil.rmtree(backup)
    live.rename(backup)
    try:
        stage.rename(live)
    except BaseException:
        restore_if_needed(live, backup)
        raise


def ensure_maa(install=None, *, check_only=False):
    install = load_config().maa_dir if install is None else Path(install).resolve()
    if install == install.parent:
        raise ValueError("Expected a MAA installation directory")
    rollback = rollback_folder(install)
    previous = rollback / "installation"
    previous_resources = rollback / "resource"
    with update_lock(install):
        if not check_only:
            clean_leftovers(install.parent, ".maa-daily-stage-*", ".maa-setup-*")
            clean_leftovers(CACHE, "maa-*", "tmp*", "arknights-*")
            clean_leftovers(CACHE / "mumu", ".mumu-setup-*")
            restore_if_needed(install, previous)
            restore_if_needed(install / "resource", previous_resources)
        if not (install / "MAA.exe").is_file():
            raise FileNotFoundError(f"MAA.exe missing at {install}")
        emit_progress("maa", "正在检查 MAA 版本")
        installed = core_version(install)
        stable, asset = release_info()
        revision, expected_resource, patch = official_resources(install)
        local_resource = resource_version(install / "resource")
        version_match = re.fullmatch(VERSION_PATTERN + r"(-[\w.-]+)?", installed)
        if not version_match:
            raise ValueError(f"Unknown local MaaCore version: {installed}")
        local_numbers = tuple(map(int, version_match.groups()[:3]))
        stable_numbers = tuple(map(int, stable[1:].split(".")))
        upgrade = local_numbers < stable_numbers or (
            local_numbers == stable_numbers and version_match.group(4) is not None
        )
        if local_numbers > stable_numbers:
            print(f"Keeping installed {installed}, which is newer than official stable {stable}.", flush=True)
        refresh = local_resource < expected_resource
        patch_changed = any(not p.is_file() or p.read_bytes() != patch for p in patch_files(install))
        print(f"MaaCore {installed}, official stable {stable}; resources {local_resource}, "
              f"official {expected_resource}; task patch {'update available' if patch_changed else 'current'}", flush=True)
        if check_only or not (upgrade or refresh or patch_changed):
            return install
        ensure_idle()
        with tempfile.TemporaryDirectory(dir=install.parent, prefix=".maa-daily-stage-") as workdir:
            work = Path(workdir)
            stage = work / "ready"
            if upgrade:
                archive = release_zip(asset)
                with heartbeat("maa", "正在解压 MAA"):
                    extract(archive, stage)
                if core_version(stage) != stable:
                    raise ValueError("Downloaded MaaCore DLL version mismatch")
                for directory in ("config", "data"):
                    if (install / directory).is_dir():
                        shutil.copytree(install / directory, stage / directory, dirs_exist_ok=True)
            elif refresh:
                shutil.copytree(install / "resource", stage / "resource")
            if upgrade or refresh:
                apply_resources(stage / "resource", work, revision, expected_resource)
            if upgrade and resource_version(stage / "resource") < local_resource:
                # Both the new package and the mirror are behind what is installed.
                shutil.copytree(install / "resource", stage / "resource", dirs_exist_ok=True)
            save_patch(stage, patch)
            with heartbeat("maa", "正在校验 MAA 资源"):
                validate_resources(stage if upgrade else install, stage if upgrade or refresh else install,
                                   stage / "cache", work)
            if upgrade:
                promote(install, stage, previous)
                print(f"MAA updated to {stable}. Previous installation: {previous}", flush=True)
            else:
                if refresh:
                    promote(install / "resource", stage / "resource", previous_resources)
                if patch_changed:
                    ensure_idle()
                    save_patch(install, patch)
        return install


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", type=Path, help="MAA directory (default: maa_dir from config.local.json)")
    parser.add_argument("--check", action="store_true", help="Report versions without changing the installation.")
    args = parser.parse_args()
    try:
        print(ensure_maa(args.install, check_only=args.check))
    except (ValueError, FileNotFoundError) as exc:
        parser.exit(1, f"{exc}\n")
