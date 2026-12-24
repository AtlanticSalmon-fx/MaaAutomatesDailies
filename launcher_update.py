"""Check the official launcher release and cache a verified Windows installer."""

import argparse
from contextlib import contextmanager
import hashlib
import io
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import stat
import sys
import threading
import time
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from maa_config import STATE_DIR
from mirror_manifest import MIRROR_HOST, fetch_verified_manifest, is_fresh, is_trusted_mirror_url


REPOSITORY = "JohnSmith-dink/MaaAutomatesDailies"
RELEASES = "https://github.com/" + REPOSITORY + "/releases"
LATEST_API = "https://api.github.com/repos/" + REPOSITORY + "/releases/latest"
INSTALLER = "MaaAutomatesDailies-windows-x64.exe"
CACHE = STATE_DIR / "launcher-updates"
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
MAX_METADATA = 1024 * 1024
MAX_INSTALLER = 256 * 1024 * 1024
TOTAL_SECONDS = 180
NUMBER = r"(?:0|[1-9][0-9]*)"


def version_tuple(value):
    if not isinstance(value, str) or not re.fullmatch(rf"{NUMBER}\.{NUMBER}\.{NUMBER}", value):
        raise ValueError("启动器版本号格式无效。")
    return tuple(int(part) for part in value.split("."))


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise TimeoutError("启动器更新检查超时。")
    return seconds


class GitHubRedirects(HTTPRedirectHandler):
    max_redirections = 3

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        host = target.netloc.lower()
        allowed_mirror = (host == MIRROR_HOST and target.path.startswith("/dl/") and ".." not in target.path)
        allowed_github = (host in ASSET_HOSTS)
        if req.full_url == LATEST_API or target.scheme != "https" or target.fragment or not (allowed_github or allowed_mirror):
            raise ValueError("下载跳转到了未获准的地址。")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, output, limit, deadline, *, exact_size=None):
    request = Request(url, headers={"User-Agent": "MaaAutomatesDailies-Updater",
                                    "Accept-Encoding": "identity"})
    digest = hashlib.sha256()
    count = 0
    with build_opener(GitHubRedirects()).open(request, timeout=min(15, remaining(deadline))) as response:
        if response.status != 200:
            raise ValueError(f"GitHub 返回了意外的 HTTP 状态 {response.status}。")
        declared = response.headers.get("Content-Length")
        if declared is not None:
            if not re.fullmatch(r"[0-9]+", declared) or int(declared) > limit:
                raise ValueError("GitHub 响应大小超出限制。")
            if exact_size is not None and int(declared) != exact_size:
                raise ValueError("安装包响应长度与 GitHub 发布信息不符。")
        while True:
            remaining(deadline)
            block = response.read1(min(256 * 1024, limit - count + 1))
            if not block:
                break
            count += len(block)
            if count > limit:
                raise ValueError("GitHub 响应超过允许大小。")
            output.write(block)
            digest.update(block)
    if exact_size is not None and count != exact_size:
        raise ValueError("下载的安装包不完整。")
    return digest.hexdigest()


def newer_asset_from_mirror(current, deadline):
    """(asset or "current", whether the manifest is recent), or None when the mirror gives no answer."""
    installed = version_tuple(current)
    payload = fetch_verified_manifest(timeout=min(10, remaining(deadline)))
    if not payload or not isinstance(payload.get("launcher"), dict):
        return None
    launcher = payload["launcher"]
    version = launcher.get("version")
    url = launcher.get("installer_url")
    size = launcher.get("installer_size")
    digest = launcher.get("installer_sha256")
    try:
        parsed = version_tuple(version)
    except ValueError:
        return None
    if (not is_trusted_mirror_url(url) or type(size) is not int or not 0 < size <= MAX_INSTALLER
            or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest)):
        return None
    asset = "current" if parsed <= installed else (version, url, size, digest)
    return asset, is_fresh(payload)


def newer_asset(current, deadline):
    answer = newer_asset_from_mirror(current, deadline)
    if answer is None:
        return newer_asset_from_github(current, deadline)
    asset, fresh = answer
    if not fresh:
        try:
            return newer_asset_from_github(current, deadline)
        except Exception:
            pass  # GitHub is out of reach: an old answer from the mirror is still better than none.
    return None if asset == "current" else asset


def newer_asset_from_github(current, deadline):
    installed = version_tuple(current)
    data = io.BytesIO()
    fetch(LATEST_API, data, MAX_METADATA, deadline)
    release = json.loads(data.getvalue())
    if not isinstance(release, dict) or release.get("draft") is not False or release.get("prerelease") is not False:
        raise ValueError("GitHub 没有返回正式发行版。")
    tag = release.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v") or release.get("html_url") != f"{RELEASES}/tag/{tag}":
        raise ValueError("正式版标签或仓库地址无效。")
    version = tag[1:]
    if version_tuple(version) <= installed:
        return None
    matches = [a for a in release.get("assets", []) if isinstance(a, dict) and a.get("name") == INSTALLER]
    url = f"{RELEASES}/download/{tag}/{INSTALLER}"
    if len(matches) != 1 or matches[0].get("browser_download_url") != url or matches[0].get("state") != "uploaded":
        raise ValueError("正式版中缺少可验证的 Windows 安装包。")
    asset = matches[0]
    size, digest = asset.get("size"), asset.get("digest")
    if (type(size) is not int or not 0 < size <= MAX_INSTALLER or not isinstance(digest, str)
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        raise ValueError("GitHub 安装包大小或 SHA-256 无效。")
    return version, url, size, digest[7:]


def check_cache_entry(path, *, directory=False):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))):
        raise ValueError(f"启动器更新缓存中的路径无效：{path.name}")
    return True


@contextmanager
def cache_lock(path, deadline):
    import msvcrt

    check_cache_entry(path)
    with path.open("a+b") as lock:
        while True:
            remaining(deadline)
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except PermissionError:
                time.sleep(min(0.25, remaining(deadline)))
        yield


def valid_file(path, size, digest, deadline):
    if not check_cache_entry(path) or path.stat().st_size != size:
        return False
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        if stream.read(2) != b"MZ":
            return False
        stream.seek(0)
        while block := stream.read(1024 * 1024):
            remaining(deadline)
            checksum.update(block)
    return checksum.hexdigest() == digest


def check_update(current, deadline):
    asset = newer_asset(current, deadline)
    if asset is None:
        return {}
    version, url, size, digest = asset
    folder = CACHE / ("v" + version)
    for parent in (CACHE.parent, CACHE, folder):
        parent.mkdir(exist_ok=True)
        check_cache_entry(parent, directory=True)
    installer, partial = folder / INSTALLER, folder / (INSTALLER + ".part")
    with cache_lock(folder / "download.lock", deadline):
        if check_cache_entry(partial):
            partial.unlink()
        if not valid_file(installer, size, digest, deadline):
            urls = [url]
            if urlsplit(url).netloc.lower() == MIRROR_HOST:
                urls.append(f"{RELEASES}/download/v{version}/{INSTALLER}")
            last_error = None
            for index, candidate_url in enumerate(urls):
                try:
                    # A slow source must leave time for the next one.
                    time_left = remaining(deadline)
                    source_deadline = deadline if index == len(urls) - 1 else time.monotonic() + time_left * 0.6
                    if check_cache_entry(partial):
                        partial.unlink()
                    with partial.open("xb+") as out:
                        actual = fetch(candidate_url, out, size, source_deadline, exact_size=size)
                        out.seek(0)
                        if actual != digest or out.read(2) != b"MZ":
                            raise ValueError("安装包未通过 SHA-256 或 Windows 文件格式校验。")
                        out.flush()
                        os.fsync(out.fileno())
                    remaining(deadline)
                    os.replace(partial, installer)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = exc
                    partial.unlink(missing_ok=True)
            if last_error is not None:
                raise last_error
    return {"version": version, "installer": str(installer.resolve()), "sha256": digest}


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--current", required=True)
    args = parser.parse_args()
    deadline = time.monotonic() + TOTAL_SECONDS
    result = Queue(1)

    def check():
        try:
            result.put(check_update(args.current, deadline))
        except Exception as exc:
            result.put(exc)

    # Windows DNS and proxy discovery can block outside a socket's read timeout.
    threading.Thread(target=check, daemon=True).start()
    try:
        reply = result.get(timeout=remaining(deadline))
    except (Empty, TimeoutError):
        reply = TimeoutError("启动器更新检查超时。")
    if isinstance(reply, Exception):
        print(json.dumps({"error": str(reply) or type(reply).__name__}, ensure_ascii=False), flush=True)
        return 1
    print(json.dumps(reply, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
