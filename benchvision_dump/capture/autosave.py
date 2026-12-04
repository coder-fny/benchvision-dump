"""Auto-inject result-saving flags when the user ran a benchmark without any.

Must run before the benchmark's argparse/click parses argv (the .pth hook
guarantees this). We only inject flags that exist on every supported
version; version-dependent flags are gated by an importlib.metadata probe.

- new CLI `vllm bench serve` + known version:
    --save-result --result-dir <home>/.incoming --result-filename bmv_<ts>.json
- new CLI `vllm bench throughput` + known version:
    --output-json <home>/.incoming/bmv_<ts>.json
- old standalone script / unknown version: only --save-result (file lands
  in the user's cwd with vLLM's default name; the scanner picks it up)

Disable with BMV_AUTO_SAVE=0. Never touches runs that already pass any
saving flag.
"""
from __future__ import annotations

import os
import re
import sys
import uuid
from datetime import datetime

from .. import config
from . import detector

# Versions where --result-dir / --result-filename / --output-json exist on
# the vllm CLI benchmarks. The flags appeared together with the CLI itself.
_MIN_CLI_RESULT_DIR = (0, 9, 0)

_ALREADY_SAVING = (
    "--save-result",
    "--append-result",
    "--result-dir",
    "--result-filename",
    "--output-json",
    "--output-file",
)


def _vllm_version_tuple():
    """Cheap version probe without importing vllm (metadata read only)."""
    try:
        from importlib import metadata

        v = metadata.version("vllm")
    except Exception:
        return None
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", v or "")
    if not m:
        return None
    return tuple(int(x) for x in m.groups())


def maybe_inject(argv, tool: str) -> list | None:
    """Mutate-and-return the injected suffix, or None when nothing to do."""
    if os.environ.get("BMV_AUTO_SAVE", "1").strip().lower() in ("0", "false", "no", "off"):
        return None
    if any(a.split("=")[0] in _ALREADY_SAVING for a in argv[1:]):
        return None

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    suffix = None

    if tool in (detector.KIND_BENCH_SERVE, detector.KIND_OLD_SCRIPT):
        suffix = ["--save-result"]
        ver = _vllm_version_tuple()
        # --result-dir/--result-filename exist on the CLI benchmarks since the
        # CLI was introduced; the old standalone script also gained them early,
        # but stay conservative: only add them for the new CLI with a known
        # recent version.
        if tool == detector.KIND_BENCH_SERVE and ver and ver >= _MIN_CLI_RESULT_DIR:
            incoming = config.incoming_dir()
            suffix += [
                "--result-dir", str(incoming),
                "--result-filename", f"bmv_{ts}_{uuid.uuid4().hex[:6]}.json",
            ]
    elif tool == detector.KIND_BENCH_THROUGHPUT:
        ver = _vllm_version_tuple()
        if ver and ver >= _MIN_CLI_RESULT_DIR:
            incoming = config.incoming_dir()
            suffix = ["--output-json", str(incoming / f"bmv_{ts}_{uuid.uuid4().hex[:6]}.json")]
        else:
            suffix = None  # throughput --output-json is not universally present

    if suffix:
        sys.argv.extend(suffix)
    return suffix
