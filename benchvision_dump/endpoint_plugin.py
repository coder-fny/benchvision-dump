"""vLLM endpoint plugin: expose ``GET /_perf_meta`` on the API server.

Registered under the ``vllm.endpoint_plugins`` entry point group. vLLM only
loads endpoint plugins that are explicitly allowlisted in ``VLLM_PLUGINS``;
the auto-hook appends :data:`benchvision_dump.perfmeta.PLUGIN_NAME` to that
variable before vLLM is imported, so ``vllm serve`` picks it up with no
change to the user's command line.

Everything here is best-effort: a failure must never break the server.
"""
import logging

# NOTE: do NOT add `from __future__ import annotations` here. FastAPI
# resolves route annotations from module globals; with postponed
# annotations the locally imported `Request` is invisible and the
# parameter silently degrades into a query parameter (HTTP 422).
from . import perfmeta

logger = logging.getLogger(__name__)


class PerfMetaPlugin:
    """Zero-argument factory target for the entry point."""

    name = perfmeta.PLUGIN_NAME
    # No task requirement: the route is useful for every server flavour and
    # must also attach on the CPU-only render server.
    required_tasks = None

    def attach_router(self, app) -> None:
        """Register the read-only metadata routes on the FastAPI app."""
        try:
            from fastapi import Request
            from fastapi.responses import JSONResponse, Response
        except Exception:  # pragma: no cover - fastapi always present in vLLM
            logger.warning("[bmv] fastapi unavailable, /_perf_meta not attached")
            return

        @app.get(perfmeta.ENDPOINT_PATH)
        async def _perf_meta(request: Request):
            # Until the engine finishes loading there is nothing trustworthy to
            # report: answer 503 so clients never archive a half-started node.
            if not perfmeta.is_ready():
                return JSONResponse({"ready": False, "reason": "not ready"}, status_code=503)
            # Decision: reuse an explicit token; empty token keeps it open
            # (the endpoint is meant for the test intranet only).
            if not perfmeta.check_auth(request.headers.get("authorization")):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            try:
                return JSONResponse(perfmeta.get_snapshot())
            except Exception:
                logger.exception("[bmv] failed to build /_perf_meta payload")
                return JSONResponse({"error": "perf_meta unavailable"}, status_code=500)

        @app.get(perfmeta.ENDPOINT_PATH + "/eplb")
        def _eplb(request: Request):
            if not perfmeta.check_auth(request.headers.get("authorization")):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            from .capture import eplb
            value = request.query_params.get("after")
            if value is not None and not (value.isdecimal() and len(value) <= 20):
                return JSONResponse({}, status_code=400)
            return eplb.snapshot(int(value) if value else None, request.query_params.get("kv"))

        @app.post(perfmeta.ENDPOINT_PATH + "/snapshots")
        def _snapshots(request: Request, payload: dict):
            if not perfmeta.check_auth(request.headers.get("authorization")):
                return JSONResponse({}, status_code=401)
            op, token, number = (payload.get(k) for k in ("op", "token", "number"))
            if (op not in ("start", "read", "close") or type(number) is not int
                    or not 0 <= number <= 86402 or not isinstance(token, str)
                    or len(token) != (0 if op == "start" else 32)):
                return JSONResponse({}, status_code=400)
            try:
                from .capture.snapshots import relay
                return Response(relay(op, token, number), media_type="application/octet-stream")
            except Exception:
                return JSONResponse({}, status_code=503)

        @app.post(perfmeta.REGISTER_PATH)
        async def _register_worker(request: Request):
            if not perfmeta.check_auth(request.headers.get("authorization")):
                return JSONResponse({"ok": False, "error": "unauthorized"}, status_code=401)
            try:
                payload = await request.json()
            except Exception:
                return JSONResponse({"ok": False, "error": "invalid json"}, status_code=400)
            try:
                perfmeta.register_worker(payload)
            except Exception:
                logger.exception("[bmv] worker registration failed")
                return JSONResponse({"ok": False}, status_code=500)
            return {"ok": True, "workers": len(perfmeta.workers())}

        logger.info("[bmv] endpoint plugin attached: %s", perfmeta.ENDPOINT_PATH)

    async def init_state(self, engine_client, state, args) -> None:
        """Seed the snapshot from vLLM's parsed args; never raise."""
        try:
            perfmeta.init_from_args(args)
            try:
                state.perf_meta_run_id = perfmeta.run_id()
            except Exception:
                pass
            # Readiness = weights loaded and /health returns 200. Nothing is
            # written to disk before that point.
            port = getattr(args, "port", None) or 8000
            # Pass the bind host: when it is a concrete address, loopback is
            # not listening and the probe has to use that address instead.
            perfmeta.start_readiness_probe(port, host=getattr(args, "host", None))
            perfmeta.on_ready(perfmeta.register_self_if_worker)
        except Exception:
            logger.exception("[bmv] perf_meta init_state failed")
