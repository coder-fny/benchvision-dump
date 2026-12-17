"""Opt-in local shell file snapshots. Never execute or publish their contents."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat

LIMIT = 512 * 1024


def snapshot(path, destination):
    """Read one explicitly selected regular shell script, not a device or pipe."""
    path = Path(path).expanduser()
    if path.suffix.lower() not in (".sh", ".bash") or not path.is_file():
        raise ValueError("需要可读的 .sh 或 .bash 文件")
    with open(path, "rb", opener=lambda p, flags: os.open(p, flags | getattr(os, "O_NONBLOCK", 0))) as src:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise ValueError("不是普通文件")
        raw = src.read(LIMIT+1)
    if not raw or len(raw) > LIMIT or b"\0" in raw:
        raise ValueError("文件为空、过大或非文本")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(destination, "xb", opener=lambda p, flags: os.open(p, flags, 0o600)) as dst:
        dst.write(raw)
    return dict(file=destination.name, sha256=hashlib.sha256(raw).hexdigest(), bytes=len(raw))


def capture_sources(root, config, mapping):
    """Only accept paths from the local benchmark configuration or environment."""
    paths = json.loads(mapping) if mapping else {}
    if not isinstance(paths, dict):
        raise ValueError("BMV_OBS_LAUNCH_SCRIPTS 需要按 target_id 指定脚本路径")
    directory = root/"launch-scripts"/"source"
    entries = {}
    for target in config["targets"]:
        key = target["target_id"]
        path = paths.get(key) or target.get("launch_script")
        if not path or not re.fullmatch(r"[a-zA-Z0-9_-]+", key):
            continue
        try:
            entries[key] = snapshot(path, directory/(key+".sh"))
        except (ValueError, TypeError, OSError, RuntimeError) as exc:
            entries[key] = {"error": type(exc).__name__}
    if entries:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        (directory/"manifest.json").write_text(
            json.dumps(dict(run_id=config["run_id"], sources=entries), indent=2), encoding="utf-8")
    return entries
