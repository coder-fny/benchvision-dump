"""Best-effort host / interpreter / vLLM / GPU info collection.

Everything here may fail (no GPU, no git, no vllm installed) -- callers get
None / [] rather than exceptions. Stdlib only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import os
import platform
import re
import shutil
import subprocess

# hide console windows for subprocess calls on Windows
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def _run(cmd, timeout=3.0):
    try:
        out = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=_CREATE_NO_WINDOW,
        )
        if out.returncode == 0:
            return out.stdout
    except Exception:
        pass
    return None


def hostname() -> str:
    import socket

    try:
        return socket.gethostname()
    except Exception:
        return ""


def user() -> str:
    for getter in (_getpass_user, _env_user):
        try:
            v = getter()
            if v:
                return v
        except Exception:
            continue
    return ""


def _getpass_user():
    import getpass

    return getpass.getuser()


def _env_user():
    return os.environ.get("USER") or os.environ.get("USERNAME") or ""


def vllm_version() -> str | None:
    try:
        from importlib import metadata

        return metadata.version("vllm")
    except Exception:
        return None


def vllm_commit() -> str | None:
    """Commit hash for source installs; parsed from the version string
    (``X.Y.ZrcN-<n>-g<hash>`` git-describe format) or via git in the package dir.
    """
    ver = vllm_version()
    if ver:
        m = re.search(r"-g([0-9a-f]{7,40})(?:[-+.]|$)", ver)
        if m:
            return m.group(1)[:12]
    try:
        import vllm  # may be heavy; only reached when version probe failed

        pkg_dir = os.path.dirname(os.path.abspath(vllm.__file__))
    except Exception:
        return None
    out = _run(["git", "-C", pkg_dir, "rev-parse", "--short", "HEAD"])
    if out:
        return out.strip()[:12]
    return None


def gpus() -> list:
    out = _run(
        [
            "nvidia-smi",
            "--query-gpu=index,name,memory.total,driver_version",
            "--format=csv,noheader,nounits",
        ]
    )
    if not out:
        return []
    gpus = []
    for line in out.strip().splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            gpus.append(
                {
                    "index": int(parts[0]),
                    "name": parts[1],
                    "memory_total_mb": int(float(parts[2])),
                    "driver": parts[3],
                }
            )
        except ValueError:
            continue
    return gpus


_NPU_ROW_RE = re.compile(r"^(\d+)\s*(.*)$")
_MEM_PAIR_RE = re.compile(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)")


def _row_cells(line: str) -> list:
    """Split a npu-smi table row into cells (drops the leading/trailing pipes)."""
    return [c.strip() for c in line.split("|")[1:-1]]


def npus() -> list:
    """Detect Ascend NPUs via ``npu-smi info``.

    Handles both layouts seen in the wild:
      - 4 columns: ``| 0 | Ascend910 | OK | ... |``   (name in its own cell)
      - 3 columns: ``| 0   Ascend910 | OK | ... |``   (index and name share a cell)

    Each NPU is followed by one row per chip; HBM usage lives on the chip
    rows, so memory is taken as the max across the chips of that NPU.
    Returns [] when npu-smi is absent or no devices are found.
    """
    out = _run(["npu-smi", "info"])
    if not out:
        return []
    lines = out.strip().splitlines()
    devices: dict = {}
    for i, line in enumerate(lines):
        if not line.startswith("|"):
            continue
        cells = _row_cells(line)
        if not cells:
            continue
        m = _NPU_ROW_RE.match(cells[0])
        if not m:
            continue
        idx = int(m.group(1))
        name = m.group(2).strip()
        if not name and len(cells) > 1 and not cells[1].isdigit():
            name = cells[1]          # 4-column layout
        if not name or name.isdigit():
            continue                 # chip row (e.g. "0   0"), not an NPU row

        # One NPU package repeats once per chip, each repeat followed by the
        # row describing that chip; merge them so A3 reports 8 packages/16 chips
        # instead of 16 half-populated entries.
        dev = devices.setdefault(
            idx,
            {"index": idx, "name": name, "chips": 0,
             "memory_total_mb": 0, "memory_used_mb": 0},
        )
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        if nxt.startswith("|"):
            sub = _row_cells(nxt)
            sm = _NPU_ROW_RE.match(sub[0]) if sub else None
            if sm and sm.group(2).strip().isdigit():
                dev["chips"] += 1
                pairs = _MEM_PAIR_RE.findall(nxt)
                if pairs:
                    used, total = pairs[-1]      # last pair is HBM used/total
                    dev["memory_used_mb"] = max(
                        dev["memory_used_mb"], int(used.replace(",", "")))
                    dev["memory_total_mb"] = max(
                        dev["memory_total_mb"], int(total.replace(",", "")))

    return [
        {
            **dev,
            "chips": dev["chips"] or 1,
            "memory_total_mb": dev["memory_total_mb"] or None,
            "memory_used_mb": dev["memory_used_mb"] or None,
        }
        for _, dev in sorted(devices.items())
    ]


def _pkg_version(name: str) -> str | None:
    try:
        from importlib import metadata

        return metadata.version(name)
    except Exception:
        return None


def cann_version() -> str | None:
    """CANN toolkit version — not a pip package, detect from standard paths."""
    import glob as _glob
    import re

    # 1. ASCEND_TOOLKIT_HOME often contains the version (e.g. .../cann-9.1.0)
    home = os.environ.get("ASCEND_TOOLKIT_HOME") or os.environ.get("ASCEND_HOME_PATH")
    if home:
        m = re.search(r"(\d+\.\d+(?:\.\d+)?)", home)
        if m:
            return m.group(1)

    # 2. version.cfg in standard Ascend dirs
    bases = (
        "/usr/local/Ascend",              # cann-X.Y.Z subdirs
        "/usr/local/Ascend/ascend-toolkit",
        "/usr/local/Ascend/latest",
        "/usr/local/Ascend/ascend-toolkit/latest",
    )
    seen_cfg = set()
    for base in bases:
        for cfg in sorted(_glob.glob(os.path.join(base, "*", "version.cfg"))) + \
                   sorted(_glob.glob(os.path.join(base, "version.cfg"))):
            if cfg in seen_cfg:
                continue
            seen_cfg.add(cfg)
            try:
                for line in open(cfg, encoding="utf-8", errors="replace"):
                    if "=" not in line:
                        continue
                    k, _, v = line.strip().partition("=")
                    if k.strip().lower() in ("package_version", "version", "cann_version"):
                        return v.strip()
            except OSError:
                continue

    # 3. version-suffixed directory name (cann-9.1.0 / 7.0.0 etc.)
    for base in ("/usr/local/Ascend", "/usr/local/Ascend/ascend-toolkit"):
        try:
            for d in sorted(os.listdir(base)):
                m = re.match(r"^(?:cann-)?(\d+\.\d+(?:\.\d+)?)$", d, re.IGNORECASE)
                if m:
                    return m.group(1)
        except OSError:
            continue
    return None


def stack_versions() -> dict:
    """Framework/accelerator stack versions: torch, torch_npu, triton, CANN."""
    out = {}
    for pip_name, key in (
        ("torch", "pytorch"),
        ("torch_npu", "torch_npu"),
        ("triton", "triton"),
        ("triton-ascend", "triton_ascend"),
    ):
        v = _pkg_version(pip_name)
        if v:
            out[key] = v
    cann = cann_version()
    if cann:
        out["cann"] = cann
    return out


def _driver_version():
    try:
        lines = Path("/usr/local/Ascend/driver/version.info").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip().lower() == "version":
            return value.strip() or None
    return None


def _board_fields(index, *args):
    out = _run(["npu-smi", "info", "-t", "board", "-i", str(index), *args]) or ""
    return {k.strip(): v.strip() for k, sep, v in (line.partition(":") for line in out.splitlines())
            if sep and v.strip() not in ("", "NA", "N/A")}


def legacy_environment(meta):
    """Only retain facts reported by that process, including on older endpoints."""
    devices = [{"type": kind, "name": name}
               for kind, key in (("npu", "npus"), ("gpu", "gpus"))
               for name in sorted({d["name"] for d in meta.get(key) or [] if d.get("name")})]
    drivers = sorted({d["driver"] for d in meta.get("gpus") or [] if d.get("driver")})
    return {"cards": devices, "cann_version": (meta.get("stack") or {}).get("cann"),
            "driver_versions": drivers or None, "pip_list": None}


def runtime_environment(host):
    profile = legacy_environment(host)
    cards = [c for c in profile["cards"] if c["type"] == "gpu"]
    drivers = set(profile["driver_versions"] or [])
    driver = _driver_version() if host.get("npus") else None
    if driver:
        drivers.add(driver)
    for device in host.get("npus", []):
        board = _board_fields(device["index"])
        chip = _board_fields(device["index"], "-c", "0")
        card = {"type": "npu", "name": device["name"]}
        for key, value in (("product", board.get("Product Name")), ("model", board.get("Model")),
                           ("npu_name", chip.get("NPU Name")), ("chip", chip.get("Chip Name"))):
            if value:
                card[key] = value
        if card not in cards:
            cards.append(card)
        if not driver and board.get("Software Version"):
            drivers.add(board["Software Version"])
    profile["cards"] = cards
    profile["driver_versions"] = sorted(drivers) or None
    out = _run([sys.executable, "-m", "pip", "--disable-pip-version-check", "list", "--format=json"],
               timeout=20)
    if out:
        try:
            profile["pip_list"] = {p["name"]: p["version"] for p in json.loads(out)}
        except (TypeError, ValueError, KeyError):
            pass
    return profile


def host_summary() -> dict:
    from . import vcsinfo

    info = {
        "hostname": hostname(),
        "user": user(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "vllm_version": vllm_version(),
        "vllm_commit": vllm_commit(),
    }
    try:
        info["stack"] = stack_versions()
    except Exception:
        pass
    # client side: tracked packages (vllm/vllm_ascend) are deliberately
    # skipped -- the benchmark machine is usually a different environment;
    # only explicitly-configured BMV_VCS_EXTRA_DIRS repos are recorded here
    try:
        vcs = vcsinfo.collect_all(include_packages=False)
    except Exception:
        vcs = {}
    if vcs:
        info["vcs"] = vcs
    gpu_list = gpus()
    info["gpus"] = gpu_list
    info["gpu_count"] = len(gpu_list)
    npu_list = npus()
    if npu_list:
        info["npus"] = npu_list
        info["npu_count"] = len(npu_list)
    info["runtime_environment"] = runtime_environment(info)
    return info
