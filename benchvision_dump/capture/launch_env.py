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


def resolve_launcher(script, cwd, initial):
    """Match literal child invocations only. Never evaluate shell code or scan cwd."""
    from .reproduction import read_small
    try:
        text = read_small(script).decode()
    except (OSError, ValueError):
        return None, initial, "unknown", set()
    candidates = []
    direct = False
    loops = {}
    exports = {}
    unknown = set()
    arg = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "serve" else None
    for line in text.splitlines():
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not words:
            continue
        if words[0] == "export":
            for item in words[1:]:
                key, sep, val = item.partition("=")
                if not NAME.fullmatch(key):
                    continue
                if sep and re.fullmatch(r"[A-Za-z0-9_./:+-]*", val):
                    exports[key] = val
                    unknown.discard(key)
                else:
                    exports.pop(key, None)
                    unknown.add(key)
        if words[0] == "for" and len(words) > 3 and words[2] == "in":
            choices = line.partition(" in ")[2].partition(";")[0].split()
            if choices and all(re.fullmatch(r"[\w-]+", v) for v in choices):
                loops[words[1]] = choices[:8]
        if words[0] == "unset":
            for key in words[1:]:
                if NAME.fullmatch(key):
                    exports.pop(key, None)
                    unknown.add(key)
        if words[0] == "exec":
            words = words[1:]
        if not words:
            continue
        cmd = Path(words[0]).name
        if cmd == "vllm" and words[1:2] == ["serve"]:
            direct = True
        if cmd in ("bash", "sh", "dash", "zsh"):
            names = words[1:2]
        elif words[0].endswith((".sh", ".bash")):
            names = words[:1]
        else:
            continue
        if not names:
            continue
        name = names[0]
        match = re.fullmatch(r"(?:\./)?\$(?:\{(\w+)\}|(\w+))(\.sh|\.bash)", name)
        if match:
            names = [v + match[3] for v in loops.get(match[1] or match[2], [])]
        for name in names:
            if len(candidates) >= 8:
                return None, initial, "unknown", set()
            if re.fullmatch(r"(?:\./)?[\w.-]+\.(?:sh|bash)", name):
                candidates.append((cwd/name, dict(exports), set(unknown)))
    if not candidates:
        return (script, initial, "parent", set()) if direct else (None, initial, "unknown", set())
    matches = []
    for child, known, uncertain in candidates:
        try:
            body = read_small(child).decode()
        except (OSError, ValueError):
            return None, initial, "unknown", set()
        for line in body.splitlines():
            if not re.match(r"^\s*exec\s+(?:\S*/)?vllm\s+serve(?:\s|$)", line):
                continue
            parts = line.split()
            if arg and len(parts)>3 and re.fullmatch(r"[\w./-]+", parts[3]) and parts[3]!=arg:
                continue
            matches.append((child, known, uncertain))
    if len(matches) == 1 and not direct:
        child, known, uncertain = matches[0]
        return child, {**initial, **known}, "inferred", uncertain
    return None, initial, "unknown", set()


def direct_exec(cwd, argv, env):
    """Look for a unique local exec command corroborated by exported values.

    Only read small, same-user regular scripts in the process working directory.
    Do not run shell expansions, traverse subdirectories or consult history.
    """
    from .reproduction import read_small
    if len(argv) < 2 or Path(argv[0]).name != "vllm" or argv[1] != "serve":
        return None
    matches = []
    with os.scandir(cwd) as entries:
        count = 0
        for i, entry in enumerate(entries):
            if i >= 512:
                return None
            if not entry.name.endswith((".sh", ".bash")) or not entry.is_file(follow_symlinks=False):
                continue
            info = entry.stat(follow_symlinks=False)
            if info.st_uid != os.getuid() or info.st_mode & 0o022:
                continue
            count += 1
            if count > 32:
                return None
            path = Path(entry.path)
            try:
                text = read_small(path).decode()
            except (ValueError, OSError):
                continue
            evidence = False
            unsets = set()
            for line in text.replace(chr(92) + "\n", "").splitlines():
                try:
                    words = shlex.split(line, comments=True)
                except ValueError:
                    continue
                if not words:
                    continue
                if words[0] == "unset":
                    unsets.update(k for k in words[1:] if NAME.fullmatch(k))
                if words[0] == "export":
                    for token in words[1:]:
                        key, sep, value = token.partition("=")
                        if (sep and value and NAME.fullmatch(key) and "$" not in value
                                and key in env and env[key] == value and not envpolicy.is_sensitive(key)):
                            evidence = True
                if not (evidence and words[0] == "exec" and len(words) == len(argv)+1
                        and Path(words[1]).name == "vllm" and words[2] == "serve"):
                    continue
                # Match literal options and simple environment substitutions only.
                for token, actual in zip(words[3:], argv[2:]):
                    ref = re.fullmatch(r"\$(?:\{(\w+)\}|(\w+))", token)
                    if ref:
                        token = env.get(ref[1] or ref[2])
                    if token != actual:
                        break
                else:
                    matches.append((path, unsets.copy()))
    return matches[0] if len(matches) == 1 else None


def capture(environ=None):
    """Do not infer script provenance from an interactive shell's initial env."""
    try:
        try:
            parent = parent_shell()
        except (OSError, ValueError, StopIteration, subprocess.SubprocessError):
            parent = None
        script, initial, cwd = parent or (None, {}, Path.cwd())
        env = dict(os.environ if environ is None else environ)
        origin, uncertain = "unknown", set()
        unsets = set()
        if script:
            script, initial, origin, uncertain = resolve_launcher(script, cwd, initial)
        elif sys.platform.startswith("linux"):
            try:
                candidate = direct_exec(Path.cwd(), sys.argv, eligible(env))
            except OSError:
                candidate = None
            if candidate:
                script, unsets = candidate
                cwd, origin = script.parent, "direct_exec"
        sources = []
        lines = declarations(script, cwd=cwd, sources=sources) if script else {}
        declarations_by_key = {}
        for name, declarations_in_file in sources:
            for key, numbers in declarations_in_file.items():
                declarations_by_key.setdefault(key, []).extend(f"{name}:{n}" for n in numbers)
        for key, locations in declarations_by_key.items():
            lines.setdefault(key, []).extend(locations)
        env["BMV_ENV_SKIP"] = ",".join((env.get("BMV_ENV_SKIP",""),initial.get("BMV_ENV_SKIP","")))
        after = eligible(env)
        before = eligible(initial, env)
        keys = set(eligible(dict.fromkeys(lines), env))
        if before and origin != "direct_exec":
            keys.update(before.keys() | after.keys())
        if origin == "inferred":
            # Outer-shell changes are not evidence that the child unset a key.
            keys.intersection_update(lines.keys() | after.keys())
        changes, values = {}, {}
        for key in sorted(keys):
            if origin == "direct_exec":
                # A shell's initial environment is not the pre-exec environment.
                status = "present" if key in after else "unset_declared" if key in unsets else "absent"
            elif key in uncertain:
                if key not in lines:
                    continue
                status = "present" if key in after else "absent"
            elif key not in after:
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
                                    origin=origin, compared=bool(before) and origin != "direct_exec", variables=changes),
                    env_snapshot=values)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RuntimeError,
            StopIteration, subprocess.SubprocessError):
        return {}
