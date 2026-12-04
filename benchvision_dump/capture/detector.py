"""Classify a running process by argv and extract the flags we care about.

`classify()` is deliberately allocation-light so autohook can call it in
every interpreter. All matching is pure string work -- no imports beyond
os/sys.

Covered launch forms (verified against vLLM 0.19.1 / 0.20.2 / 0.21.1rc):

- ``vllm serve <model> ...``                     -> server
- ``python -m vllm.entrypoints.openai.api_server --model ...`` -> server
- ``vllm bench serve ...``                       -> bench_serve
- ``vllm bench throughput ...``                  -> bench_throughput
- ``python benchmark_serving.py ...``            -> old_script
- ``./benchmark_serving.py ...`` (shebang)       -> old_script
- ``python benchmark_throughput.py ...``         -> old_script
"""
from __future__ import annotations

KIND_BENCH_SERVE = "bench_serve"
KIND_BENCH_THROUGHPUT = "bench_throughput"
KIND_OLD_SCRIPT = "old_script"
KIND_SERVER = "server"

BENCH_KINDS = (KIND_BENCH_SERVE, KIND_BENCH_THROUGHPUT, KIND_OLD_SCRIPT)

_VLLM_BIN_NAMES = {"vllm", "vllm.exe", "vllm-script.py"}
_OLD_BENCH_SCRIPTS = ("benchmark_serving.py", "benchmark_throughput.py")
_SERVER_MODULES = (
    "vllm.entrypoints.openai.api_server",
    "vllm.entrypoints.api_server",
)

# Flags that consume the following token as their value. Union of bench and
# serve flags we parse; unknown "--flag value" pairs fall back to boolean,
# which only affects flags we do not care about.
_VALUE_FLAGS = {
    "--base-url", "--host", "--port", "--endpoint", "--served-model-name",
    "--model", "--tokenizer", "--dataset-name", "--dataset-path",
    "--num-prompts", "--request-rate", "--burstiness", "--max-concurrency",
    "--seed", "--temperature", "--label", "--metadata", "--result-dir",
    "--result-filename", "--output-json", "--output-file", "--metric-percentiles",
    "--percentile-metrics", "--random-input-len", "--random-output-len",
    "--random-range-ratio", "--sharegpt-input-len", "--sharegpt-output-len",
    "--custom-output-len", "--input-len", "--output-len", "--api-key",
    "--header", "--extra-body",
    "--save-result-filename", "--ramp-up-strategy", "--ramp-up-start-rps",
    "--ramp-up-end-rps", "--goodput", "--tokenizer-mode", "--max-model-len",
    "--gpu-memory-utilization", "--tensor-parallel-size", "--pipeline-parallel-size",
    "--max-num-seqs", "--max-num-batched-tokens", "--kv-cache-dtype",
    "--quantization", "--dtype", "--block-size",
    "--distributed-executor-backend", "--uds", "--ssl-certfile",
    "--ssl-keyfile", "--api-server-count", "--kv-transfer-config",
}
_BOOLEAN_FLAGS = {
    "--save-result", "--append-result", "--save-detailed", "--ignore-eos",
    "--insecure", "--disable-frontend-multiprocessing", "--disable-log-requests",
    "--disable-log-stats", "--enable-lora", "--grpc", "--headless",
    "--enable-prefix-caching", "--enable-chunked-prefill", "--trust-remote-code",
    "--enforce-eager", "--disable-log-requests", "--no-enable-prefix-caching",
    "--no-enable-chunked-prefill", "--disable-frontend-multiprocessing",
}


def _basename(path: str) -> str:
    return (path or "").replace("\\", "/").rsplit("/", 1)[-1].lower()


def classify(argv) -> str | None:
    """Return one of KIND_*, or None for processes we do not touch."""
    if not argv:
        return None
    argv = list(argv)
    base = _basename(argv[0])

    if base in _VLLM_BIN_NAMES:
        rest = argv[1:]
        if not rest:
            return None
        if rest[0] == "serve":
            return KIND_SERVER
        if rest[0] == "bench" and len(rest) >= 2:
            if rest[1] == "serve":
                return KIND_BENCH_SERVE
            if rest[1] == "throughput":
                return KIND_BENCH_THROUGHPUT
        return None

    if base.startswith("python"):
        for i in range(1, min(len(argv), 5)):
            if argv[i] == "-m" and i + 1 < len(argv) and argv[i + 1] in _SERVER_MODULES:
                return KIND_SERVER
            if _basename(argv[i]) in _OLD_BENCH_SCRIPTS:
                return KIND_OLD_SCRIPT
        return None

    # `python -m vllm.entrypoints.openai.api_server`: argv[0] becomes the
    # module file path itself (the -m switch is not part of sys.argv)
    norm = (argv[0] or "").replace("\\", "/").lower()
    if base == "api_server.py" and "vllm" in norm:
        return KIND_SERVER

    if base in _OLD_BENCH_SCRIPTS:
        # direct shebang execution
        return KIND_OLD_SCRIPT

    return None


def parse_flags(argv):
    """Minimal argparse-compatible scan: ``--flag value`` / ``--flag=value`` /
    known boolean flags; everything else is positional.

    Returns ``(flags: dict[str, str|True], positionals: list[str])``.
    """
    flags: dict = {}
    positionals: list = []
    tokens = list(argv)
    i = 0
    # Skip the interpreter token for `python script.py ...` forms.
    if tokens and _basename(tokens[0]).startswith("python"):
        tokens = tokens[1:]
        # skip -m/-u/-3.x style interpreter switches
        while tokens and tokens[0].startswith("-") and not tokens[0].startswith("--"):
            if tokens[0] in ("-m", "-W", "-X", "-E"):
                tokens = tokens[2:] if len(tokens) > 1 else tokens[1:]
            else:
                tokens = tokens[1:]
    elif tokens and _basename(tokens[0]) in _VLLM_BIN_NAMES:
        tokens = tokens[1:]
        # skip the vllm subcommand words (serve / bench / serve)
        if tokens and tokens[0] == "serve":
            tokens = tokens[1:]
        elif tokens and tokens[0] == "bench" and len(tokens) > 1:
            tokens = tokens[2:]
    elif tokens and _basename(tokens[0]) in _OLD_BENCH_SCRIPTS:
        tokens = tokens[1:]

    n = len(tokens)
    i = 0
    while i < n:
        tok = tokens[i]
        if tok.startswith("--") and len(tok) > 2:
            if "=" in tok:
                key, _, val = tok.partition("=")
                flags[key] = val
                i += 1
                continue
            if tok in _VALUE_FLAGS:
                if i + 1 < n:
                    flags[tok] = tokens[i + 1]
                    i += 2
                    continue
            flags[tok] = True
            i += 1
        elif tok.startswith("-") and len(tok) > 1 and not tok.startswith("--"):
            # short flags, ignore
            i += 1
        else:
            positionals.append(tok)
            i += 1
    return flags, positionals


def bench_target(argv) -> dict:
    """Extract benchmark result-location and endpoint info from argv."""
    flags, _pos = parse_flags(argv)

    save = flags.get("--save-result") is True
    append = flags.get("--append-result") is True
    result_dir = flags.get("--result-dir")
    result_filename = flags.get("--result-filename")
    output_json = flags.get("--output-json") or flags.get("--output-file")

    base_url = flags.get("--base-url")
    if not base_url:
        host = flags.get("--host", "127.0.0.1")
        port = flags.get("--port", "8000")
        base_url = f"http://{host}:{port}"

    return {
        "has_save": save or append or bool(result_filename or result_dir and save),
        "save": save,
        "append": append,
        "result_dir": result_dir,
        "result_filename": result_filename,
        "output_json": output_json,
        "base_url": base_url.rstrip("/"),
        "label": flags.get("--label"),
        "model": flags.get("--model"),
        "num_prompts": flags.get("--num-prompts"),
        "request_rate": flags.get("--request-rate"),
        "dataset_name": flags.get("--dataset-name"),
        "dataset_path": flags.get("--dataset-path"),
    }


def _pd_role_from_kv_config(flags) -> str | None:
    """Extract PD role from --kv-transfer-config JSON.

    kv_role: "kv_producer" (prefill), "kv_consumer" (decode), "kv_both".
    kv_rank: 0 → prefill, 1 → decode.
    """
    raw = flags.get("--kv-transfer-config")
    if not raw or raw is True:
        return None
    import json
    try:
        cfg = json.loads(raw) if isinstance(raw, str) else raw
    except (ValueError, TypeError):
        return None
    if not isinstance(cfg, dict):
        return None
    kv_role = cfg.get("kv_role")
    if kv_role == "kv_producer":
        return "prefill"
    if kv_role == "kv_consumer":
        return "decode"
    if kv_role == "kv_both":
        return "both"
    # Fallback: kv_rank 0=prefill, 1=decode
    kv_rank = cfg.get("kv_rank")
    if kv_rank == 0:
        return "prefill"
    if kv_rank == 1:
        return "decode"
    return None


def server_target(argv) -> dict:
    """Extract listen address / model from a `vllm serve` style argv."""
    flags, positionals = parse_flags(argv)
    host = flags.get("--host")
    port = flags.get("--port", "8000")
    model = flags.get("--model")
    if not model:
        for p in positionals:
            if not p.startswith("-"):
                model = p
                break
    return {
        "host": host,          # None means bind-all
        "port": str(port),
        "model": model,
        "api_key": flags.get("--api-key"),
        "grpc": flags.get("--grpc") is True,
        "role": _pd_role_from_kv_config(flags),
    }
