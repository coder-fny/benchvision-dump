"""Git/VCS info for the code under test.

Captured per run (client side, via envinfo) and per server session:

- by default, one entry per package in ``BMV_VCS_PACKAGES`` (default
  ``vllm,vllm_ascend``): pip metadata version plus git info when the package
  resolves to a source checkout (repo found by walking up from the package dir)
- any extra repos via ``BMV_VCS_EXTRA_DIRS=dir1,dir2`` (self-developed engines,
  patched forks, ...); each dir contributes an entry named after the directory

All git calls are short-timeout subprocesses; failures degrade to empty info.
"""
from __future__ import annotations

import os
import subprocess

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# platform-backend packages tracked by default (import names)
DEFAULT_PACKAGES = ("vllm", "vllm_ascend")


def _run_git(repo_dir: str, *args, timeout: float = 3.0):
    try:
        out = subprocess.run(
            ["git", "-C", repo_dir, *args],
            capture_output=True, text=True, timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        if out.returncode == 0:
            return out.stdout.strip()
    except Exception:
        pass
    return None


def find_repo_dir(start_dir: str, max_up: int = 4):
    """Walk up from start_dir looking for a .git directory."""
    d = os.path.abspath(start_dir)
    for _ in range(max_up):
        if os.path.isdir(os.path.join(d, ".git")):
            return d
        parent = os.path.dirname(d)
        if parent == d:
            break
        d = parent
    return None


def collect_repo(repo_dir: str):
    commit = _run_git(repo_dir, "rev-parse", "--short", "HEAD")
    if not commit:
        return None
    branch = (
        _run_git(repo_dir, "branch", "--show-current")
        or _run_git(repo_dir, "rev-parse", "--abbrev-ref", "HEAD")
    )
    status = _run_git(repo_dir, "status", "--porcelain") or ""
    dirty = sum(1 for line in status.splitlines() if line.strip())
    last = _run_git(repo_dir, "log", "-1", "--format=%s")
    return {
        "commit": commit,
        "branch": branch or None,
        "dirty_files": dirty,
        "last_commit": last[:120] if last else None,
    }


def _package_spec_dir(import_name: str):
    """Directory of an installed package, without executing it."""
    try:
        import importlib.util

        spec = importlib.util.find_spec(import_name)
        if spec and spec.origin:
            return os.path.dirname(os.path.abspath(spec.origin))
    except Exception:
        pass
    return None


def package_entry(import_name: str):
    """pip version + git info for one tracked package; None when absent."""
    entry: dict = {}
    try:
        from importlib import metadata

        version = metadata.version(import_name)
        if version:
            entry["version"] = version
    except Exception:
        pass
    pkg_dir = _package_spec_dir(import_name)
    if pkg_dir:
        repo = find_repo_dir(pkg_dir)
        if repo:
            info = collect_repo(repo)
            if info:
                entry.update(info)
    return entry if entry else None


def _default_packages() -> list:
    raw = os.environ.get("BMV_VCS_PACKAGES", "").replace(";", ",")
    names = [n.strip() for n in raw.split(",") if n.strip()]
    return names or list(DEFAULT_PACKAGES)


def collect_all(include_packages: bool = True) -> dict:
    """{"vllm": {...}, "vllm_ascend": {...}, "<dirname>": {...}}.

    ``include_packages=False`` skips the tracked packages (vllm / vllm_ascend
    / BMV_VCS_PACKAGES) and only reports BMV_VCS_EXTRA_DIRS entries -- used on
    the client side, where the benchmark machine is usually a different
    environment and its vllm version would be meaningless.
    """
    out: dict = {}

    if include_packages:
        for name in _default_packages():
            try:
                entry = package_entry(name)
            except Exception:
                entry = None
            if entry:
                out[name] = entry

    for extra in (os.environ.get("BMV_VCS_EXTRA_DIRS") or "").replace(";", ",").split(","):
        extra = extra.strip()
        if not extra:
            continue
        path = os.path.abspath(os.path.expanduser(extra))
        info = collect_repo(find_repo_dir(path) or path)
        if info:
            name = os.path.basename(path.rstrip("/\\")) or f"repo{len(out) + 1}"
            if name in out:
                name = f"{name}_{len(out) + 1}"
            out[name] = info
    return out
