"""Generate local, role-specific launch references from recorded process arguments."""
import json
import re
import shlex

from ..capture.envpolicy import launch_argv

ROLES = {"p": "P", "prefill": "P", "d": "D", "decode": "D"}
EXTRA = set("""host port nnodes node-rank master-addr master-port trust-remote-code
attention-config.indexer-kv-dtype data-parallel-rank data-parallel-address data-parallel-rpc-port
data-parallel-size-local headless disable-log-requests enable-log-requests tokenizer
max-num-partial-prefills max-long-partial-prefills speculative-model load-format
max-seq-len-to-capture max-logprobs seed enable-auto-tool-choice tool-call-parser
reasoning-parser enable-sleep-mode disable-custom-all-reduce""".split())
CONFIGS = {"additional-config", "kv-transfer-config", "compilation-config", "-O",
           "speculative-config", "profiler-config", "attention-config"}
KEYS = set("""engine_id kv_port kv_connector_extra_config use_ascend_direct prefill decode
dp_size tp_size pcp_size pp_size enable_fused_mc2 pcp_indexer_strategy pcp_indexer_merge_backend
profiler torch_profiler_dir cudagraph_capture_sizes max_cudagraph_capture_size use_inductor
model enforce_eager draft_tensor_parallel_size""".split())
ENV = re.compile(r"HCCL_(?:CONNECT_TIMEOUT|EXEC_TIMEOUT|OP_EXPANSION_MODE|SOCKET_IFNAME|MODE)|"
                 r"VLLM_(?:VERSION|USE_V2_MODEL_RUNNER|KV_CACHE_LAYOUT|WORKER_MULTIPROC_METHOD)|"
                 r"PYTORCH_NPU_ALLOC_CONF|ASCEND_(?:A3_ENABLE|TRANSFER_TIMEOUT)|GLOO_SOCKET_IFNAME")
PRIVATE = re.compile(r"://[^/\s]*@|(?:token|password|secret|signature|api[_-]?key)=|"
                     r"\b(?:hf_|sk-|ghp_|github_pat_)[a-z0-9_-]{8,}", re.I)


def clean(value, keys):
    if isinstance(value, dict):
        return {k: clean(v, keys) for k, v in value.items() if k in keys}
    if isinstance(value, list):
        return [clean(v, keys) for v in value]
    if isinstance(value, str) and (PRIVATE.search(value) or "\n" in value or "\r" in value):
        return "***"
    return value


def script(instance, role, flags, aliases, nested, environment):
    """Use a positive list for both options and nested JSON fields."""
    argv = launch_argv(instance.get("launch_argv"))
    if "serve" not in argv:
        return None
    tail = argv[argv.index("serve")+1:]
    allowed = flags | EXTRA | CONFIGS
    keys = nested | KEYS
    parts = [["vllm", "serve"]]
    active = "model"
    for arg in tail:
        if arg.startswith("-"):
            flag, sep, arg = arg.partition("=")
            active = aliases.get(flag, flag.removeprefix("--").replace("_", "-"))
            if active not in allowed:
                active = None
                continue
            parts.append([flag])
            if not sep:
                continue
        if not active:
            continue
        if active in CONFIGS and not arg.isdecimal():
            try:
                parsed = json.loads(arg)
                if not isinstance(parsed, dict):
                    raise ValueError
                arg = json.dumps(clean(parsed, keys), ensure_ascii=False, separators=(",", ":"))
            except (ValueError, RecursionError):
                parts.pop()
                active = None
                continue
        parts[-1].append(clean(arg, keys))
        if active != "served-model-name":
            active = None
    if len(parts) == 1 and len(parts[0]) == 2:
        return None
    lines = ["#!/usr/bin/env bash", f"# {role} 侧 · 按进程参数还原，仅保留选定参数和环境变量。请核对后使用。"]
    for key, value in sorted((instance.get("env_snapshot") or {}).items()):
        if isinstance(value, str) and (environment.fullmatch(key) or ENV.fullmatch(key)):
            lines.append("export "+key+"="+shlex.quote(clean(value, keys)))
    lines.append(" \\\n  ".join(shlex.join(part) for part in parts))
    return "\n".join(lines)+"\n"
