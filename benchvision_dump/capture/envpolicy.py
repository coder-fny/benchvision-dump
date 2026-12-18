"""Environment-variable capture policy (server-side snapshots only).

Whitelist performance-related variable prefixes so that:

- secrets never land on the shared storage dir (matching keys are masked),
- config diffs between runs are not drowned in PATH/PWD style noise.

User overrides:
- ``BMV_ENV_EXTRA=TRITON_,MYTEAM_``   add prefixes (comma separated)
- ``BMV_ENV_SKIP=RAY_``               drop prefixes or exact names
- ``BMV_ENV_ALL=1``                   capture everything (still masked)
"""
from __future__ import annotations

import os
import re
import shlex

DEFAULT_PREFIXES = (
    "VLLM_",
    "ASCEND_",
    "HCCL_",
    "LMCACHE_",
    "CUDA",          # CUDA_VISIBLE_DEVICES, CUDA_HOME, CUDA_DEVICE_MAX_CONNECTIONS...
    "NCCL_",
    "TORCH_",
    "RAY_",
    "OMP_",
    "BMV_",
    "TRITON_",
    "PYTORCH_",
    "ATB_",
    "GLOO_",
    "MOONCAKE_",
    "DSV41_",
)

DEFAULT_EXACT = (
    "LD_LIBRARY_PATH",
    "PYTHONPATH",
    "TP_SOCKET_IFNAME",
    "IR_AB_DIR",
    "MMC_LOCAL_CONFIG_PATH",
    "CPU_AFFINITY_CONF",
    "PYTHONHASHSEED",
    "HF_HOME",
    "HF_HUB_OFFLINE",
    "HF_HUB_ENABLE_HF_TRANSFER",
    "HF_TOKEN",           # captured but masked: knowing it was set matters
    "OPENAI_API_KEY",     # ditto
    "NVIDIA_VISIBLE_DEVICES",
)

_SENSITIVE_SUFFIXES = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL", "PASSWD")
# Suffixes that must match with a separator, so that e.g. ``..._DISK`` or
# ``..._TASK`` are not mistaken for credential names.
_SENSITIVE_QUALIFIED_SUFFIXES = ("_AK", "_SK", "_AK_ID", "_SECRET_KEY", "_SECRET_ID")
_SENSITIVE_EXACT = {
    "VLLM_API_KEY",
    "HF_TOKEN",
    "OPENAI_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
    "GITHUB_TOKEN",
    "BMV_UPLOAD_TOKEN",
    "BMV_UPLOAD_HEADERS",
}

MASK = "***"


def _csv(name: str) -> list:
    return [p for p in os.environ.get(name, "").replace(";", ",").split(",") if p]


def effective_rules(environ=None) -> tuple:
    """Return (prefixes, exact_names, skips, capture_all) after BMV_ENV_* overrides."""
    env = environ if environ is not None else os.environ
    prefixes = list(DEFAULT_PREFIXES)
    exact = set(DEFAULT_EXACT)
    for p in (env.get("BMV_ENV_EXTRA") or "").replace(";", ",").split(","):
        p = p.strip()
        if not p:
            continue
        if p.endswith("_"):
            prefixes.append(p)
        else:
            exact.add(p)
    skips = {s.strip() for s in (env.get("BMV_ENV_SKIP") or "").replace(";", ",").split(",") if s.strip()}
    prefixes = [p for p in prefixes if p not in skips]
    exact = {e for e in exact if e not in skips}
    capture_all = env.get("BMV_ENV_ALL", "").strip().lower() in ("1", "true", "yes", "on")
    return tuple(prefixes), exact, skips, capture_all


def is_sensitive(name: str) -> bool:
    up = name.upper()
    if up in _SENSITIVE_EXACT:
        return True
    for suf in _SENSITIVE_SUFFIXES:
        if up.endswith(suf) or f"{suf}_" in up:
            return True
    for suf in _SENSITIVE_QUALIFIED_SUFFIXES:
        if up.endswith(suf):
            return True
    return False


def mask_value(key, value):
    if (is_sensitive(key) or re.search(r"COOKIE|AUTHORIZATION|PRIVATE_KEY|APIKEY", key, re.I)
            or "-----BEGIN " in value or re.search(r"://[^/\s]+@|[?&](?:signature|token|password|access_token)=|^Bearer\s", value, re.I)):
        return MASK
    return value


def collect(environ=None) -> dict:
    """Snapshot the whitelist variables, masking sensitive values."""
    env = environ if environ is not None else os.environ
    prefixes, exact, skips, capture_all = effective_rules(env)
    out = {}
    for key in sorted(env):
        if (key in skips or key.startswith("BMV_OBS_") or
                any(key.startswith(p) for p in skips if p.endswith("_"))):
            continue
        if not capture_all:
            if key in exact:
                pass
            elif not any(key.startswith(p) for p in prefixes):
                continue
        out[key] = mask_value(key, env[key])
    return out


def launch_argv(argv):
    """Mask credential options while preserving argv boundaries and quoting."""
    if not isinstance(argv, (list, tuple)) or not all(isinstance(a, str) for a in argv):
        return []
    out = []
    mask_values = False
    for arg in argv:
        if arg.startswith("-"):
            option, sep, _ = arg.partition("=")
            name = option.lstrip("-").replace("-", "_")
            sensitive = is_sensitive(name) or name.lower() in {"header", "headers"}
            mask_values = sensitive and not sep
            out.append(option + "=" + MASK if sensitive and sep else arg)
        else:
            out.append(MASK if mask_values else arg)
    return out


def instance_launch(meta):
    argv = launch_argv(meta.get("launch_argv") or meta.get("argv"))
    snapshot = meta.get("env_snapshot")
    env = None
    if isinstance(snapshot, dict):
        env = {k: mask_value(k, v) for k, v in snapshot.items()
               if isinstance(k, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]*", k)
               and isinstance(v, str)}
    return {
        **({"launch_env": meta["launch_env"]} if meta.get("launch_env") else {}),
        "launch_argv": argv,
        "launch_command": shlex.join(argv),
        "env_snapshot": env,
        **({k:meta[k] for k in ("env_baseline_id","_env_baseline")}
           if "env_baseline_id" in meta and "_env_baseline" in meta else {}),
        "env_commands": [f"export {k}={shlex.quote(v)}" for k, v in sorted((env or {}).items())],
    }
