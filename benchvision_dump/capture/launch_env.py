"""Compare the original launcher environment with the service at process entry."""
import subprocess
import os
from pathlib import Path
import re
import shlex
import sys

from . import envpolicy

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
NOISE = {"_", "SHLVL", "PWD", "OLDPWD", "BASHOPTS", "SHELLOPTS"}


def eligible(env, rules=None):
    _, _, skips, _ = envpolicy.effective_rules(env if rules is None else rules)
    return {k: v for k, v in env.items() if NAME.fullmatch(k) and k not in NOISE
            and not k.startswith(("BMV_OBS_", "BMV_ENV_")) and k not in skips
            and not any(k.startswith(x) for x in skips if x.endswith("_"))}


def declarations(path, *, cwd=None, sources=None):
    """Best effort only. Never evaluate script expressions or execute source."""
    from .reproduction import read_small
    found = {}
    try:
        text = read_small(path).decode()
    except (ValueError, OSError):
        return found
    for number, line in enumerate(text.splitlines(), 1):
        try:
            parts = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not parts:
            continue
        if (sources is not None and len(sources) < 8 and len(parts) == 2
                and parts[0] in ("source", ".") and "/" in parts[1]
                and re.fullmatch(r"[./A-Za-z0-9_-]+", parts[1])):
            nested = cwd / parts[1]
            if nested.parent.resolve() == path.parent.resolve():
                sources.append((nested.name, declarations(nested)))
            continue
        if parts[0] in ("export", "unset"):
            kind = parts.pop(0)
        elif parts[:2] in (["declare", "-x"], ["typeset", "-x"]):
            kind, parts = "export", parts[2:]
        else:
            kind = "assignment"
        for part in parts:
            key, eq, _ = part.partition("=")
            if not NAME.fullmatch(key) or (kind == "assignment" and not eq):
                break
            found.setdefault(key, []).append(number)
    return found


def parent_shell():
    """Only inspect the immediate same-user shell. Never parse -c or history."""
    from .reproduction import read_small, _mac_data
    pid = os.getppid()
    if pid <= 1:
        return None
    if sys.platform.startswith("linux"):
        root = Path("/proc", str(pid))
        if root.stat().st_uid != os.getuid():
            return None
        argv = read_small(root/"cmdline").decode().rstrip("\0").split("\0")
        cwd = root/"cwd"
        initial = {}
    elif sys.platform == "darwin":
        argv, cwd, initial = _mac_data(pid)
        cwd = Path(cwd)
    else:
        return None
    if not argv or Path(argv[0]).name.lstrip("-") not in ("bash", "sh", "dash", "zsh"):
        return None
    if sys.platform.startswith("linux"):
        try:
            entries = read_small(root/"environ", 262144).decode().split("\0")
            initial = dict(item.split("=", 1) for item in entries if "=" in item)
        except (OSError, ValueError):
            pass
    script = None
    for arg in argv[1:]:
        if arg.startswith("-") and re.fullmatch("-[euxv]+", arg):
            continue
        if arg and not arg.startswith("-"):
            script = cwd / arg
        break
    # Bash keeps the opened script on fd 255 even after changing cwd.
    if script and sys.platform.startswith("linux"):
        try:
            opened = Path(os.readlink(root/"fd/255"))
            if opened.name == script.name and opened.is_absolute():
                script = opened
        except OSError:
            pass
    return script, initial, cwd


def capture(environ=None):
    """Do not infer script provenance from an interactive shell's initial env."""
    try:
        parent = parent_shell()
        if not parent:
            return {}
        script, initial, cwd = parent
        sources = []
        lines = declarations(script, cwd=cwd, sources=sources) if script else {}
        declarations_by_key = {}
        for name, declarations_in_file in sources:
            for key, numbers in declarations_in_file.items():
                declarations_by_key.setdefault(key, []).extend(f"{name}:{n}" for n in numbers)
        for key, locations in declarations_by_key.items():
            lines.setdefault(key, []).extend(locations)
        env = dict(os.environ if environ is None else environ)
        env["BMV_ENV_SKIP"] = ",".join((env.get("BMV_ENV_SKIP",""),initial.get("BMV_ENV_SKIP","")))
        after = eligible(env)
        before = eligible(initial, env)
        keys = set(eligible(dict.fromkeys(lines), env))
        if before:
            keys.update(before.keys() | after.keys())
        changes, values = {}, {}
        for key in sorted(keys):
            if key not in after:
                status = "removed" if key in before else "absent"
            elif not before:
                status = "present"
            elif key not in before:
                status = "added"
            elif after[key] != before[key]:
                status = "changed"
            elif key in lines:
                status = "same"
            else:
                continue
            changes[key] = dict(status=status, lines=lines.get(key, []))
            if key in after:
                values[key] = envpolicy.mask_value(key, after[key])
        if not changes and not script:
            return {}
        return dict(launch_env=dict(script=script.name if script else None,
                                    compared=bool(before), variables=changes),
                    env_snapshot=values)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            StopIteration, subprocess.SubprocessError):
        return {}
