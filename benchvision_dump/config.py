"""Central path / option resolution shared by capture, store and CLI.

All configurable items can be set via ``settings.json`` (in the data root)
or the legacy ``BMV_*`` environment variables. Env vars take precedence
for CI/automation overrides; settings.json is the day-to-day config path.

Stdlib only -- this module is imported by the auto-hook path.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

_TRUTHY = ("1", "true", "yes", "on")

# Map BMV_* env var names to settings.json keys.
_ENV_KEY_MAP = {
    "BMV_HOME": "home_dir",
    "BMV_DEBUG": "debug",
    "BMV_DISABLE": "disable",
    "BMV_SERVER_DEV_MODE": "server_dev_mode",
    "BMV_STALE_HOURS": "stale_hours",
    "BMV_VCS_EXTRA_DIRS": "vcs_extra_dirs",
    "BMV_UPLOAD_URL": "upload_url",
    "BMV_UPLOAD_TOKEN": "upload_token",
    "BMV_UPLOAD_HEADERS": "upload_headers",
}

_settings_cache: dict | None = None


# Pre-0.2.8 installs wrote settings.json into the package dir (site-packages);
# still honoured so existing deployments keep their config after upgrade.
_LEGACY_SETTINGS = Path(__file__).resolve().parent / "settings.json"


def _settings_file_path() -> Path:
    """Where settings.json lives.

    Resolution (never reads settings.json itself — avoids recursion):
    1. ``BMV_HOME`` env var
    2. ``~/.benchmark_vision/settings.json`` (default, survives pip upgrades)
    3. legacy package-dir location, only when it already exists
    """
    env = os.environ.get("BMV_HOME")
    if env:
        return Path(env).expanduser() / "settings.json"
    default = Path.home() / ".benchmark_vision" / "settings.json"
    if not default.exists() and _LEGACY_SETTINGS.exists():
        return _LEGACY_SETTINGS
    return default


def _load_settings() -> dict:
    """Lazy-load settings.json once. Returns a dict (empty on missing/invalid)."""
    global _settings_cache
    if _settings_cache is not None:
        return _settings_cache
    _settings_cache = {}
    try:
        with open(_settings_file_path(), "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            _settings_cache = {k: v for k, v in data.items() if not k.startswith("obs_")}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass
    return _settings_cache


def reload_settings() -> None:
    """Force re-read settings.json (used by CLI after editing the file)."""
    global _settings_cache
    _settings_cache = None
    _load_settings()


def _setting(key: str, env_name: str, default=None):
    """Precedence: env var > settings.json > default."""
    val = os.environ.get(env_name)
    if val is not None:
        return val
    return _load_settings().get(key, default)


def _setting_bool(key: str, env_name: str, default: bool = False) -> bool:
    val = os.environ.get(env_name)
    if val is not None:
        return val.strip().lower() in _TRUTHY
    sval = _load_settings().get(key)
    if sval is not None:
        if isinstance(sval, bool):
            return sval
        return str(sval).strip().lower() in _TRUTHY
    return default


def env_flag(name: str, default: str = "") -> bool:
    """Check a BMV_* env flag with settings.json fallback.

    ``name`` is the env var name (e.g. ``BMV_SERVER_DEV_MODE``); the
    corresponding settings.json key is looked up via ``_ENV_KEY_MAP``.
    """
    val = os.environ.get(name)
    if val is not None:
        return val.strip().lower() in _TRUTHY
    key = _ENV_KEY_MAP.get(name)
    if key:
        sval = _load_settings().get(key)
        if sval is not None:
            if isinstance(sval, bool):
                return sval
            return str(sval).strip().lower() in _TRUTHY
    return default.strip().lower() in _TRUTHY


def settings_path() -> Path:
    """Return the resolved settings.json path (for CLI display)."""
    return _settings_file_path()


_DEFAULT_SETTINGS = {
    "home_dir": "~/.benchmark_vision",
    "debug": False,
    "disable": False,
    "server_dev_mode": True,
    "stale_hours": 6.0,
    "vcs_extra_dirs": [],
    "upload_url": "",
    "upload_token": "",
    "upload_headers": {},
}


def ensure_default_settings() -> bool:
    """Create settings.json with defaults if it doesn't exist yet.

    Returns True if the file was created, False if it already existed.
    """
    path = _settings_file_path()
    if path.exists():
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(path, dict(_DEFAULT_SETTINGS))
        # Populate the cache so subsequent calls see the new file.
        global _settings_cache
        _settings_cache = None
        _load_settings()
        return True
    except OSError:
        return False


def all_settings() -> dict:
    """Return the effective configuration as a flat dict (env + settings + defaults)."""
    s = _load_settings()
    out = {}
    for env_name, key in _ENV_KEY_MAP.items():
        env_val = os.environ.get(env_name)
        if env_val is not None:
            out[key] = env_val
        elif key in s:
            out[key] = s[key]
    return out


def home_dir() -> Path:
    """Storage root. Override with settings.json ``home_dir`` or BMV_HOME."""
    hd = _setting("home_dir", "BMV_HOME")
    if hd:
        return Path(str(hd)).expanduser()
    return Path.home() / ".benchmark_vision"


def runs_dir(home: Path | None = None) -> Path:
    return (home or home_dir()) / "runs"


def servers_dir(home: Path | None = None) -> Path:
    return (home or home_dir()) / "servers"


def pending_dir(home: Path | None = None) -> Path:
    return (home or home_dir()) / "pending"


def incoming_dir(home: Path | None = None) -> Path:
    return (home or home_dir()) / ".incoming"


def trash_dir(home: Path | None = None) -> Path:
    return (home or home_dir()) / ".trash"


def stale_hours() -> float:
    """Pending markers older than this are considered aborted runs."""
    val = _setting("stale_hours", "BMV_STALE_HOURS", "6")
    try:
        return max(0.1, float(val))
    except (ValueError, TypeError):
        return 6.0


def is_disabled() -> bool:
    """Global kill switch: settings.json ``disable``, BMV_DISABLE, or marker file."""
    if _setting_bool("disable", "BMV_DISABLE"):
        return True
    try:
        return (home_dir() / "disabled").exists()
    except Exception:
        return False


def is_debug() -> bool:
    return _setting_bool("debug", "BMV_DEBUG")


def vcs_extra_dirs() -> list:
    """Extra repository directories for VCS version capture."""
    val = _setting("vcs_extra_dirs", "BMV_VCS_EXTRA_DIRS", "")
    if isinstance(val, list):
        return [str(d) for d in val if d]
    return [d for d in str(val).split(":") if d] if val else []


def atomic_write_json(path: Path, obj) -> None:
    """Write JSON atomically: tempfile in the same dir + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".bmv-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(tmp, str(path))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: Path):
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        return json.load(f)
