"""Export a local, privacy-sanitized diagnostic ZIP to the user's Desktop."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import platform
import re
import sys
import zipfile

from maa_config import CONFIG_FILE, STATE_DIR

CST = timezone(timedelta(hours=8))
CORE_LOG_TAIL_BYTES = 2 * 1024 * 1024


def _username_patterns(username=None, home=None):
    patterns = []
    home_path = Path(home) if home is not None else Path.home()
    candidates = []
    if username:
        candidates.append(username)
    env_user = os.environ.get("USERNAME")
    if env_user:
        candidates.append(env_user)
    if home_path.name:
        candidates.append(home_path.name)
    seen = set()
    for name in candidates:
        low = name.lower()
        if not name or low in seen:
            continue
        seen.add(low)
        escaped = re.escape(name)
        # Replace user profile directory segments and standalone username references.
        patterns.append(re.compile(r"([\\/]Users[\\/])" + escaped + r"(?=[\\/\"'\s,;:]|$)", re.IGNORECASE))
        patterns.append(re.compile(r"(\\\\Users\\\\)" + escaped + r"(?=\\\\|\"|'|\s|,|;|:|$)", re.IGNORECASE))
        patterns.append(re.compile(r"(?<![A-Za-z0-9_])" + escaped + r"(?![A-Za-z0-9_])", re.IGNORECASE))
    return patterns


def sanitize_text(text, *, username=None, home=None):
    if not text:
        return text
    result = text
    for index, pattern in enumerate(_username_patterns(username=username, home=home)):
        if index % 3 < 2:
            result = pattern.sub(r"\1<user>", result)
        else:
            result = pattern.sub("<user>", result)
    # Whatever name is left there, such as the short form ZHANGS~1.
    return re.sub(r"([\\/]Users[\\/]{1,2})[^\\/\"'\s,;:<>|]+", r"\1<user>", result, flags=re.IGNORECASE)


def export_diagnostics(output_dir=None, *, state_dir=None, app_dir=None, launcher_version="0.10.0",
                       now=None, username=None, home=None):
    state = Path(state_dir) if state_dir is not None else STATE_DIR
    app = Path(app_dir) if app_dir is not None else CONFIG_FILE.parent
    now = now or datetime.now(CST)
    today = (now.astimezone(CST) - timedelta(hours=4)).date()
    desktop = Path(output_dir) if output_dir is not None else (Path(home) if home else Path.home()) / "Desktop"
    desktop.mkdir(parents=True, exist_ok=True)
    archive_name = f"MaaAutomatesDailies-diag-{now.strftime('%Y%m%d-%H%M%S')}.zip"
    archive_path = desktop / archive_name

    def add_text_file(zf, arcname, source_path, tail_bytes=None):
        try:
            if tail_bytes is None:
                raw = source_path.read_text(encoding="utf-8", errors="replace")
            else:
                with source_path.open("rb") as handle:
                    size = handle.seek(0, os.SEEK_END)
                    handle.seek(max(0, size - tail_bytes))
                    data = handle.read()
                if size > tail_bytes:
                    # Start on a whole line, not in the middle of one.
                    data = data[data.find(b"\n") + 1:]
                raw = data.decode("utf-8", errors="replace")
        except OSError:
            return
        zf.writestr(arcname, sanitize_text(raw, username=username, home=home).encode("utf-8"))

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. System & launcher metadata
        sys_info = {
            "exported_at": now.isoformat(timespec="seconds"),
            "launcher_version": launcher_version,
            "windows_version": platform.platform(),
            "windows_release": platform.release(),
            "windows_build": platform.version(),
            "python_version": platform.python_version(),
        }
        zf.writestr(
            "system_info.json",
            sanitize_text(json.dumps(sys_info, ensure_ascii=False, indent=2), username=username, home=home).encode("utf-8"),
        )

        # 2. Today and yesterday logs
        logs_dir = state / "logs"
        for offset in (0, 1):
            day_str = (today - timedelta(days=offset)).isoformat()
            log_file = logs_dir / f"{day_str}.log"
            if log_file.is_file():
                add_text_file(zf, f"logs/{day_str}.log", log_file)
        # The launcher's own run log (button clicks, exit codes, messages shown on the page).
        launcher_log = logs_dir / "launcher.log"
        if launcher_log.is_file():
            add_text_file(zf, "logs/launcher.log", launcher_log)

        # MaaCore's own log (maa_run.py points its user dir at state/core): which screen MAA saw
        # at each step. Only the end of it; the backup is the log before the last rotation.
        core_debug = state / "core" / "debug"
        for name in ("asst.log", "asst.bak.log"):
            core_log = core_debug / name
            if core_log.is_file():
                add_text_file(zf, f"core/{name}", core_log, tail_bytes=CORE_LOG_TAIL_BYTES)

        # 3. Last 7 days of run records under runs/ (exclude notifications/ tokens and lock/tmp files)
        valid_days = {(today - timedelta(days=i)).isoformat() for i in range(7)}
        runs_dir = state / "runs"
        if runs_dir.is_dir():
            for inst_dir in sorted(runs_dir.iterdir()):
                if not inst_dir.is_dir():
                    continue
                for day_dir in sorted(inst_dir.iterdir()):
                    if not day_dir.is_dir() or day_dir.name not in valid_days:
                        continue
                    for item in sorted(day_dir.rglob("*")):
                        if not item.is_file():
                            continue
                        rel_parts = [part.lower() for part in item.relative_to(day_dir).parts]
                        if "notifications" in rel_parts:
                            continue
                        if item.suffix.lower() in (".lock", ".tmp"):
                            continue
                        rel = item.relative_to(state).as_posix()
                        add_text_file(zf, rel, item)

        # 4. config.local.json and daily_tasks.json
        for filename in ("config.local.json", "daily_tasks.json"):
            candidate = app / filename
            if candidate.is_file():
                add_text_file(zf, f"config/{filename}", candidate)

    return archive_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", default="0.10.0")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    try:
        path = export_diagnostics(output_dir=args.output_dir, launcher_version=args.version)
    except Exception as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), flush=True)
        return 1
    print(json.dumps({"path": str(path)}, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
