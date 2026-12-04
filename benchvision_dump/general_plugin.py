"""Fallback for vLLM builds without ``vllm.endpoint_plugins``.

Decision (2026-12-02): keep both paths so we are not pinned to vLLM 0.30.

- Preferred: the native ``vllm.endpoint_plugins`` entry point (see
  :mod:`benchvision_dump.endpoint_plugin`).
- Fallback: this module is registered under ``vllm.general_plugins``; when the
  native API is missing it lightly patches ``build_app`` so the same routes are
  attached. Patching is best-effort and never raises into vLLM.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


def _native_endpoint_plugins_available() -> bool:
    try:
        from vllm.plugins.endpoint_plugins.interface import EndpointPlugin  # noqa: F401

        return True
    except Exception:
        return False


def _patch_build_app() -> None:
    """Attach /_perf_meta by wrapping the legacy ``build_app``."""
    try:
        from vllm.entrypoints.openai import api_server
    except Exception:
        logger.debug("[bmv] api_server not importable; fallback patch skipped")
        return

    original = getattr(api_server, "build_app", None)
    if original is None or getattr(original, "_bmv_patched", False):
        return

    def build_app_with_perf_meta(*args, **kwargs):
        app = original(*args, **kwargs)
        try:
            from .endpoint_plugin import PerfMetaPlugin

            PerfMetaPlugin().attach_router(app)
        except Exception:
            logger.exception("[bmv] fallback route attach failed")
        return app

    build_app_with_perf_meta._bmv_patched = True
    api_server.build_app = build_app_with_perf_meta
    logger.info("[bmv] legacy vLLM detected: /_perf_meta attached via build_app patch")


def register() -> None:
    """Entry point target for the ``vllm.general_plugins`` group."""
    from . import perfmeta

    if perfmeta.disabled():
        return
    if _native_endpoint_plugins_available():
        # Native path is in charge; the .pth hook allowlists it in VLLM_PLUGINS.
        return
    _patch_build_app()
