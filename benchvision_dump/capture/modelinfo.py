"""Read a model's HuggingFace config.json to extract architecture and key
dimensions for canonical model identification.

When ``vllm serve --model /some/path`` starts, the model directory contains a
``config.json`` with fields like ``architectures``, ``hidden_size``,
``num_hidden_layers`` etc.  These dimensions uniquely identify the model
regardless of the path used to launch it, so two deployments of the same model
on different machines group together on the platform.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

# Fields extracted from HuggingFace config.json for model identification.
_CONFIG_FIELDS = (
    "architectures",
    "model_type",
    "hidden_size",
    "num_hidden_layers",
    "num_attention_heads",
    "intermediate_size",
    "num_key_value_heads",
    "key_value_head_dim",
    "vocab_size",
    "max_position_embeddings",
    "torch_dtype",
    "quantization_config",
)

_QUANT_FILES = (
    "quant_model_description.json",
    "quant_description.json",
    "quant_description",
    "quant_description.txt",
)
# quant_model_description.json can enumerate every weight tensor; the real
# GLM-5.2 file is about 17 MB. This limit still excludes model weights.
_MAX_QUANT_DESCRIPTION_BYTES = 32 * 1024 * 1024


def _quant_token(value: object) -> str | None:
    """Normalize a quantization description into a compact display token."""
    text = str(value or "")
    import re
    m = re.search(r"w(\d+)a(\d+)", text, re.IGNORECASE)
    if m:
        return f"W{m.group(1)}A{m.group(2)}"
    for token in ("BF16", "FP16", "FP8", "INT4", "INT8", "GPTQ", "AWQ"):
        if re.search(rf"(?<![A-Z0-9]){token}(?![A-Z0-9])", text, re.IGNORECASE):
            return token
    return None


def _find_quant_description(model_dir: Path) -> tuple[str | None, str | None, str | None]:
    """Return (normalized token, source filename, short raw summary)."""
    for filename in _QUANT_FILES:
        path = model_dir / filename
        try:
            if not path.is_file() or path.stat().st_size > _MAX_QUANT_DESCRIPTION_BYTES:
                continue
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        token = _quant_token(raw)
        if filename.endswith(".json"):
            try:
                obj = json.loads(raw)
                flat = json.dumps(obj, ensure_ascii=False)[:12000]
                token = token or _quant_token(flat)
                raw = flat
            except json.JSONDecodeError:
                pass
        if token:
            return token, filename, raw[:1000]
    return None, None, None


def _resolve_model_dir(model_path: str | None) -> Path | None:
    """Resolve a --model argument to a local directory containing config.json."""
    if not model_path:
        return None
    p = Path(model_path).expanduser()
    # Direct local path
    if (p / "config.json").is_file():
        return p
    # HuggingFace cache: ~/.cache/huggingface/hub/models--Org--Name/snapshots/<hash>/
    cache_root = Path.home() / ".cache" / "huggingface" / "hub"
    # Normalise: "Qwen/Qwen2.5-7B" -> "models--Qwen--Qwen2.5-7B"
    safe = model_path.replace("/", "--")
    if not safe.startswith("models--"):
        safe = "models--" + safe
    model_cache = cache_root / safe
    if model_cache.is_dir():
        snapshots = model_cache / "snapshots"
        if snapshots.is_dir():
            for sub in snapshots.iterdir():
                if (sub / "config.json").is_file():
                    return sub
    return None


def read_config(model_path: str | None) -> dict | None:
    """Read config.json from a model path and extract key fields.

    Returns a dict with the extracted fields plus ``canonical_name`` —
    a unified model name derived from architecture + dimensions, or
    ``_name_or_path`` when it looks like a HuggingFace repo id.
    Returns None when config.json cannot be found or parsed.
    """
    model_dir = _resolve_model_dir(model_path)
    if model_dir is None:
        return None
    try:
        with open(model_dir / "config.json", encoding="utf-8", errors="replace") as f:
            cfg = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(cfg, dict):
        return None

    out = {}
    for key in _CONFIG_FIELDS:
        if key in cfg:
            out[key] = cfg[key]

    # _name_or_path: HuggingFace stores the original repo id here when the
    # model was downloaded from the Hub.  Use the last path segment as a
    # human-friendly canonical name.
    name_path = cfg.get("_name_or_path") or model_path or ""
    name_path = str(name_path).rstrip("/")
    # If it looks like "Org/Model-Name", take the last segment.
    if "/" in name_path:
        name_path = name_path.rsplit("/", 1)[-1]

    # Build canonical name: prefer _name_or_path, fall back to
    # architecture + key dimensions.
    arch = out.get("architectures")
    arch_str = arch[0] if isinstance(arch, list) and arch else (str(arch) if arch else "")
    hs = out.get("hidden_size")
    nl = out.get("num_hidden_layers")

    if name_path and not os.path.isabs(name_path) and "/" not in name_path:
        # Looks like a clean model name (e.g. "Qwen2.5-7B-Instruct")
        canonical = name_path
    elif arch_str and hs and nl:
        # e.g. "Qwen2ForCausalLM-3584x28"
        arch_short = arch_str.replace("ForCausalLM", "").replace("ForConditionalGeneration", "")
        canonical = f"{arch_short}-{hs}x{nl}"
    elif name_path:
        canonical = name_path
    else:
        canonical = arch_str or "unknown"

    out["canonical_name"] = canonical
    out["config_dir"] = str(model_dir)
    quantization, quant_file, quant_summary = _find_quant_description(model_dir)
    if quantization:
        out["quantization"] = quantization
        out["quant_description_file"] = quant_file
        out["quant_description_summary"] = quant_summary
    return out
