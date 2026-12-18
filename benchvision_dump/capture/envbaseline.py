"""Content-addressed, masked environment baselines shared with the benchmark."""
import hashlib
import json
import os
import re
import socket
import tempfile
from pathlib import Path

from .. import config
from . import envpolicy


def digest(env):
    raw = json.dumps(sorted(env.items()), ensure_ascii=False, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode()).hexdigest()


def path_for(ref):
    if not isinstance(ref, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", ref):
        raise ValueError("无效的环境基线 ID")
    return config.home_dir() / "env-baselines" / (ref[7:] + ".json")


def active_path():
    # Containers can share both hostname and BMV_HOME. On Linux the mount
    # namespace distinguishes them while remaining stable across their processes.
    ns = Path("/proc/self/ns/mnt")
    scope = socket.gethostname() + (os.readlink(ns) if ns.exists() else "")
    return config.home_dir() / "env-baselines" / "active" / hashlib.sha256(scope.encode()).hexdigest()


def validate(ref, env):
    if not isinstance(env, dict) or not all(isinstance(k, str) and re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", k)
            and isinstance(v, str) and (not envpolicy.is_sensitive(k) or v == envpolicy.MASK)
            and not k.startswith("BMV_OBS_") for k, v in env.items()) or digest(env) != ref:
        raise ValueError("环境基线内容与标识不匹配")
    return env


def remember(ref, env):
    path = path_for(ref)
    validate(ref, env)
    if not path.exists():
        config.atomic_write_json(path, env)


def comparison_env():
    """Private comparison input. Never send unchanged custom variables to the benchmark."""
    _, _, skips, _ = envpolicy.effective_rules()
    return {k: envpolicy.mask_value(k, v) for k, v in os.environ.items()
            if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", k) and allowed(k, skips)}


def allowed(key, skips):
    return (not key.startswith("BMV_OBS_") and key not in skips and
            not any(key.startswith(prefix) for prefix in skips if prefix.endswith("_")))


def initialize(args):
    active = active_path()
    try:
        state = config.read_json(active)
    except FileNotFoundError:
        state = None
    if args.reset or not isinstance(state, dict):
        # 0.6.2 stored only a digest. Preserve the original comparison point for
        # keys it actually captured; start tracking other keys at upgrade time.
        current = comparison_env()
        if isinstance(state, str) and not args.reset:
            previous = validate(state, config.read_json(path_for(state)))
            prefixes, exact, _, all_keys = envpolicy.effective_rules()
            current = {k:v for k,v in current.items() if not (all_keys or k in exact or k.startswith(prefixes))}
            current.update({k:envpolicy.mask_value(k,v) for k,v in previous.items()})
        state = {"version": 2, "env": current, "source": getattr(args, "source", "manual")}
        active.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=active.parent, mode="w", delete=False) as f:
            json.dump(state, f)
        try:
            if args.reset or active.exists() and isinstance(config.read_json(active), str):
                os.replace(f.name, active)
            else:
                try:
                    os.link(f.name, active)
                except FileExistsError:
                    pass
        finally:
            Path(f.name).unlink(missing_ok=True)
    print(f"环境基线已初始化 · {active}")
    return 0


def capture(startup=None):
    current = envpolicy.collect()
    try:
        state = config.read_json(active_path())
    except FileNotFoundError:
        return {"env_snapshot": current}
    prefixes, exact, skips, all_keys = envpolicy.effective_rules()
    if isinstance(state, str):
        # An old service home may be used before the one-click upgrade runs.
        base = validate(state, config.read_json(path_for(state)))
        if any(not allowed(k, skips) or not (all_keys or k in exact or k.startswith(prefixes)) for k in base):
            return {"env_snapshot": current}
        return {"env_snapshot":current, "env_baseline_id":state, "_env_baseline":base}

    before = {k:v for k,v in state["env"].items() if allowed(k, skips)}
    after = comparison_env()
    # Preserve unchanged declarations on both sides so they are not new keys.
    declared = (startup or {}).get("launch_env", {}).get("variables", {})
    # Only the regular allowlist and actual changes leave this container.
    keys = {k for k in before.keys() | after.keys()
            if k in declared or all_keys or k in exact or k.startswith(prefixes) or before.get(k) != after.get(k)}
    keys.difference_update({"_", "SHLVL", "PWD", "OLDPWD", "BASHOPTS", "SHELLOPTS"})
    base = {k:before[k] for k in keys if k in before}
    snapshot = {k:after[k] for k in keys if k in after}
    variables = {}
    for k in keys:
        if before.get(k) == after.get(k) and k not in declared:
            continue
        if k not in after:
            status = "removed" if k in before else "absent"
        elif k not in before:
            status = "added"
        else:
            status = "changed" if before[k] != after[k] else "same"
        variables[k] = dict(status=status, lines=declared.get(k, {}).get("lines", []))
    info = dict((startup or {}).get("launch_env", {}))
    info.update(compared=True, baseline=state.get("source", "manual"), variables=variables)
    return {"env_snapshot":snapshot, "env_baseline_id":digest(base), "_env_baseline":base,
            "launch_env":info}


def compact(member):
    """Keep base transport data ephemeral and save it once in this host's store."""
    ref = member.get("env_baseline_id")
    if not ref or "_env_baseline" not in member:
        return dict(member)
    base, env = member["_env_baseline"], member["env_snapshot"]
    remember(ref, base)
    result = {k:v for k,v in member.items() if k not in ("env_snapshot","env_commands","_env_baseline")}
    result["env_delta"] = {
        "added": {k:v for k,v in env.items() if k not in base},
        "changed": {k:{"from":base[k],"to":v} for k,v in env.items() if k in base and base[k]!=v},
        "removed": sorted(base.keys()-env.keys()),
    }
    return result


def references(record):
    server = record.get("server") or {}
    return {node["env_baseline_id"] for node in [server, *(server.get("instances") or [])]
            if node.get("env_baseline_id")}
