"""Auto-hook entry point. A one-line ``benchvision_hook.pth`` in site-packages
imports this module at every interpreter start.

Contract (see README):
- never raises, never prints (unless BMV_DEBUG=1)
- non-benchmark / non-server processes: a few string comparisons, nothing else
- BMV_DISABLE=1 or <BMV_HOME>/disabled -> no-op
- benchmark processes: pending marker + signal hooks + (optionally) injected
  save flags at startup; capture + record write at exit
- `vllm serve` processes: server-session record at startup, ended_at at exit
"""
import atexit
import json
import os
import sys
import threading
import time

_TRUTHY = ("1", "true", "yes", "on")
_VLLM_BIN = {"vllm", "vllm.exe", "vllm-script.py"}
_OLD_SCRIPTS = ("benchmark_serving.py", "benchmark_throughput.py")
_SERVER_MODULES = (
    "vllm.entrypoints.openai.api_server",
    "vllm.entrypoints.api_server",
)


def _debug(msg: str) -> None:
    if os.environ.get("BMV_DEBUG", "").strip().lower() in _TRUTHY:
        print(f"[bmv] {msg}", file=sys.stderr)


def _quick_classify(argv) -> str:
    """String-only process classification; mirrors detector.classify.

    Duplicated inline so ordinary processes never import the capture stack.
    """
    if not argv:
        return None
    base = (argv[0] or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    if base in _VLLM_BIN:
        rest = argv[1:]
        if rest and rest[0] == "serve":
            return "server"
        if len(rest) >= 2 and rest[0] == "bench":
            if rest[1] == "serve":
                return "bench_serve"
            if rest[1] == "throughput":
                return "bench_throughput"
        return None
    if base.startswith("python"):
        for i in range(1, min(len(argv), 5)):
            if argv[i] == "-m" and i + 1 < len(argv) and argv[i + 1] in _SERVER_MODULES:
                return "server"
            if (argv[i] or "").replace("\\", "/").rsplit("/", 1)[-1].lower() in _OLD_SCRIPTS:
                return "old_script"
        return None
    # python -m vllm.entrypoints.openai.api_server -> argv[0] is the module file path
    norm = (argv[0] or "").replace("\\", "/").lower()
    if base == "api_server.py" and "vllm" in norm:
        return "server"
    if base in _OLD_SCRIPTS:
        return "old_script"
    return None


def _all_vllm_plugin_names() -> list:
    """Names of every plugin vLLM would load when VLLM_PLUGINS is unset."""
    try:
        from importlib.metadata import entry_points

        eps = entry_points()
        names = set()
        groups = list(getattr(eps, "groups", []) or [])
        for group in groups:
            if not group.startswith("vllm."):
                continue
            try:
                selected = eps.select(group=group)
            except Exception:
                selected = eps.get(group, [])  # type: ignore[union-attr]
            for ep in selected:
                names.add(ep.name)
        return sorted(names)
    except Exception:
        return []


def _enable_endpoint_plugin() -> None:
    """Allowlist our /_perf_meta plugin before vLLM reads vllm.envs.

    Endpoint plugins are only loaded when explicitly named in VLLM_PLUGINS;
    appending (never replacing) keeps any user allowlist intact.
    """
    from benchvision_dump import perfmeta
    from benchvision_dump.perfmeta import PLUGIN_NAME

    if perfmeta.disabled():
        _debug("perf tracker disabled by VLLM_PERF_TRACKER_DISABLE")
        return

    cur = os.environ.get("VLLM_PLUGINS")
    if cur is None:
        # vLLM semantics: unset means "load every plugin" (platform, general,
        # ...). Writing just our name would turn that into an allowlist and
        # drop the platform plugin, which breaks device detection
        # (`Failed to infer device type` on Ascend). Enumerate what would have
        # loaded anyway and keep all of it.
        names = _all_vllm_plugin_names()
        if not names:
            # Enumeration failed: prefer a working server without our route.
            _debug("cannot enumerate vllm plugins; skipping injection")
            return
        if PLUGIN_NAME not in names:
            names.append(PLUGIN_NAME)
        os.environ["VLLM_PLUGINS"] = ",".join(names)
        return
    if cur.strip() == "":
        # Decision: an explicit empty string means "no plugins at all".
        # Respect it instead of silently re-enabling ours.
        _debug("VLLM_PLUGINS is empty; leaving it untouched")
        return
    parts = [p.strip() for p in cur.split(",") if p.strip()]
    if PLUGIN_NAME not in parts:
        parts.append(PLUGIN_NAME)
        os.environ["VLLM_PLUGINS"] = ",".join(parts)


def _fetch_perf_meta(target):
    """Pull server metadata over HTTP; fan out to P/D instances when needed."""
    try:
        from benchvision_dump import perfmeta

        from benchvision_dump.capture import pdinfo

        base = target.get("base_url")
        urls = perfmeta.pd_endpoints()
        topo = pdinfo.fetch(base)
        expected = (topo or {}).get("expected")
        if not urls and topo:
            urls = [
                f"http://{inst['host']}:{inst['port']}"
                for role in ("prefill", "decode") for inst in topo.get(role, [])
            ]
        if urls:
            metas = perfmeta.fetch_many(urls)
            complete = len(metas) == len(urls)
        else:
            meta = perfmeta.fetch(base)
            if not meta:
                return None
            if meta.get("instances"):
                if expected and any(sum(m.get("role") == r for m in meta["instances"]) != n
                                    for r, n in expected.items()):
                    return None
                return meta
            if topo:
                return None  # Router known, but its membership could not be fetched.
            if meta.get("role") not in ("prefill", "decode"):
                return meta
            metas = [meta]
            complete = True
        if not metas:
            return None
        if expected:
            complete = complete and all(sum(m.get("role") == role for m in metas) == count
                                        for role, count in expected.items())
        agg = dict(metas[0])
        agg["instances"] = [perfmeta.instance_summary(m) for m in metas]
        agg["ready"] = complete and all(m.get("ready") is True for m in metas)
        role = agg.get("role")
        if complete and len(metas) == 1 and role in ("prefill", "decode"):
            agg["topology_mode"] = role + "_only"
        else:
            agg["role"] = "pd_aggregate"
            agg["topology_mode"] = "pd_disaggregated"
            agg["run_id"] = "pd:" + "+".join(str(m.get("run_id")) for m in metas)
        return agg
    except Exception:
        return None


def _server_from_meta(meta: dict) -> dict:
    """Adapt /_perf_meta into the legacy ``server`` record field."""
    from benchvision_dump import perfmeta

    info = {}
    for key in ("model", "tensor_parallel_size", "pipeline_parallel_size",
                "data_parallel_size", "served_model_name"):
        if meta.get(key) is not None:
            info[key] = meta[key]
    return {
        "source": "perf_meta",
        "run_id": meta.get("run_id"),
        "base_url": None,
        "info": info,
        "env_snapshot": meta.get("env_snapshot"),
        **{k:meta[k] for k in ("env_baseline_id","_env_baseline") if k in meta},
        "launch_argv": meta.get("argv"),
        "session_id": None,
        "meta": perfmeta.summarize(meta),
        "instances": meta.get("instances"),
    }


def _append_history(record: dict) -> None:
    """Append one line to <home>/perf_history.jsonl (design section 4)."""
    try:
        from benchvision_dump import config

        path = config.home_dir() / "perf_history.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        _debug("failed to append perf_history.jsonl")


_PD_ROLES = {
    "prefill_only": {"prefill"},
    "decode_only": {"decode"},
    "pd_disaggregated": {"prefill", "decode"},
}


def _should_archive(record: dict, perf_meta) -> bool:
    """Double gate: server ready AND benchmark produced valid metrics."""
    if not perf_meta or perf_meta.get("ready") is not True:
        return False
    if (record or {}).get("status") not in ("ok", "partial"):
        return False
    metrics = record.get("metrics")
    if not metrics:
        return False
    import math

    if not record.get("argv") or not record.get("benchmark_command"):
        return False
    server = record.get("server") or {}
    members = [server]
    required_roles = _PD_ROLES.get(record.get("topology_mode"))
    if required_roles:
        if record.get("result_kind") == "serve" and not metrics.get("completed"):
            return False
        members = server.get("instances") or []
        if len(required_roles) == 1 and len(members) != 1:
            return False
        if {m.get("role") for m in members} != required_roles:
            return False
        if not all(m.get("ready") is True and m.get("run_id") for m in members):
            return False
    for member in members:
        if not member.get("launch_argv") or not member.get("launch_command"):
            return False
        if not isinstance(member.get("env_snapshot"), dict) or not isinstance(member.get("env_commands"), list):
            return False
        if required_roles and not member["env_commands"] and "_env_baseline" not in member:
            return False
    # Request counts and wall-clock duration alone do not measure performance.
    if not any(isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value)
               for key, value in metrics.items()
               if "throughput" in key or "latency" in key or key.endswith(("_per_second", "_ms"))
               or key.endswith(("_ttft_s", "_tpot_s", "_itl_s", "_e2el_s"))):
        return False
    # Some benchmark formats have no request count (e.g. latency results).
    return "completed" not in metrics or metrics["completed"] > 0


def _on_bench_exit(kind: str, injected, t0: float, sampler=None) -> None:
    if sampler is not None:
        if sampler.owner != os.getpid():
            return
        sampler.stop()
    try:
        from benchvision_dump.capture import detector, envinfo, recorder, result_scan, runstate, serverinfo

        runstate.record_exit_status()
        target = detector.bench_target(sys.argv)
        path, obj, rkind = result_scan.find_result(t0, target)
        if sampler is not None and path is not None:
            sampler.final_snapshot()

        env = envinfo.host_summary()
        perf_meta = _fetch_perf_meta(target)
        if perf_meta:
            server = _server_from_meta(perf_meta)
        else:
            server = None
            try:
                server = serverinfo.fetch(target.get("base_url"))
            except Exception:
                pass

        record = recorder.build_record(
            tool=kind,
            argv=sys.argv,
            result_path=path,
            result_obj=obj,
            result_kind=rkind,
            target=target,
            server=server,
            run_state=runstate.state(),
            env=env,
            injected=bool(injected),
            perf_meta=perf_meta,
        )
        # Double gate (decision 2026-12-02): archive only when the server was
        # actually ready AND the benchmark produced valid metrics. Anything
        # else is dropped silently so the platform never sees half data.
        if not _should_archive(record, perf_meta):
            _debug(
                f"skip archive: server_ready={(perf_meta or {}).get('ready')} "
                f"status={record.get('status')}"
            )
            runstate.delete_marker()
            if record.get("metrics") and record.get("status") in ("ok","partial"):
                # Missing server identity must not suppress the client's own report.
                from .auto_report import publish
                local = recorder.pd_archive(dict(record, server={"cluster_run_id":None, "instances":[]}))
                local["reproduction"] = runstate.state().get("reproduction") or {}
                local["client_only"] = True
                publish(local, archived=False)
            return

        record = recorder.pd_archive(record)
        # vLLM records request starts on the benchmark process perf_counter.
        # Preserve the clock mapping at capture time, never on the report host.
        starts = record["metrics"].get("start_times")
        if isinstance(starts, list) and starts and len(starts) == record["metrics"].get("completed"):
            now = time.perf_counter()
            if all(type(t) in (int, float) and 0 < t <= now for t in starts):
                first = time.time() - (now - min(starts))
                if first >= t0:
                    record["first_request_unix"] = first
        from .capture import reproduction
        reproduction.attach(record, runstate.state().get("reproduction", {}), perf_meta)
        if sampler is not None:
            try:
                info = sampler.finish(record["id"])
                if info and info.get("path"):
                    record["metrics_timeseries"] = info
                elif info:
                    record["metrics_collection_error"] = info.get("error")
            except Exception:
                _debug("failed to save metrics time series")
            sampler = None
        saved = recorder.save(record)
        _append_history(record)
        from .auto_report import publish
        publish(record)
        runstate.delete_marker()
        if path is not None:
            result_scan.maybe_cleanup_injected(path, bool(injected))

        _debug(f"captured {kind} -> {saved} (status={record['status']})")
    except Exception:
        import traceback

        _debug("capture failed:\n" + traceback.format_exc())

    finally:
        if sampler is not None:
            try:
                sampler.finish()
            except Exception:
                _debug("failed to close metrics stream")


def _install_m_launcher_watch() -> None:
    """`python -m pkg.mod`: at .pth time sys.argv == ['-m', *args] -- the
    module name is not in argv yet (runpy rewrites argv[0] later). Watch for
    the server module being loaded as __main__ and classify then; this fires
    before the module body runs, so still early enough for VLLM_SERVER_DEV_MODE.
    """
    import sys

    class _Watcher:
        def find_spec(self, fullname, path=None, target=None):
            try:
                if fullname in _SERVER_MODULES:
                    sys.meta_path.remove(self)
                    if sys.argv and sys.argv[0] == "-m":
                        # record the real entry point instead of the bare '-m'
                        sys.argv[0] = fullname
                    _handle_server()
            except Exception:
                pass
            return None  # never intercept; normal import machinery continues

    sys.meta_path.insert(0, _Watcher())


def _handle_server() -> None:
    from benchvision_dump.capture import detector, serversession, launch_env

    startup = launch_env.capture()

    try:
        _enable_endpoint_plugin()
    except Exception:
        _debug("failed to enable the /_perf_meta endpoint plugin")

    serversession.start(sys.argv, detector.server_target(sys.argv), startup=startup)
    atexit.register(serversession.finish)
    from . import perfmeta
    if not perfmeta.disabled() and os.getenv("BMV_METRICS", "1").lower() not in ("0","false","off","no"):
        from .capture import eplb
        eplb.install(owner=True)
    _debug(f"server session tracked (pid={os.getpid()})")


def _bootstrap() -> None:
    t0 = time.time()
    # Fast-path kill switch: env var only (avoid file I/O for non-target processes).
    if os.environ.get("BMV_DISABLE", "").strip().lower() in _TRUTHY:
        return
    if os.environ.get("BMV_OBS_EPLB"):
        try:
            from .capture import eplb
            eplb.install()
        except Exception:
            _debug("EPLB history unavailable in worker")
    kind = _quick_classify(sys.argv)
    if kind is None:
        # python -m form: classify late, when the module actually loads
        if (sys.argv or [""])[0] == "-m":
            _install_m_launcher_watch()
        return
    # Target process: now it's worth checking settings.json + marker file.
    from benchvision_dump import config
    if config.is_disabled():
        _debug("disabled by settings or marker file")
        return

    if kind == "server":
        _handle_server()
        return

    # benchmark process
    from benchvision_dump.capture import autosave, runstate

    runstate.install(kind, sys.argv)
    from .capture import reproduction
    runstate.note("reproduction", reproduction.current())
    start_meta = None
    try:
        from benchvision_dump import perfmeta

        start_meta = perfmeta.fetch((runstate.state().get("target") or {}).get("base_url"))
        if start_meta:
            runstate.note("server_run_id_start", perfmeta.run_id_of(start_meta))
    except Exception:
        pass
    injected = autosave.maybe_inject(sys.argv, kind)
    sampler = None
    if kind == "bench_serve" or any(os.path.basename(a) == "benchmark_serving.py" for a in sys.argv[:5]):
        try:
            from benchvision_dump.capture import metrics_process

            sampler = metrics_process.launch(
                (runstate.state().get("target") or {}).get("base_url"), start_meta
            )
        except Exception:
            _debug("metrics sampler unavailable")
    atexit.register(_on_bench_exit, kind, injected, t0, sampler)
    if injected:
        _debug(f"injected {' '.join(injected)}")
    _debug(f"tracking {kind} (pid={os.getpid()})")


try:
    _bootstrap()
except Exception:
    import os as _os
    import sys as _sys
    import traceback as _tb

    if _os.environ.get("BMV_DEBUG", "").strip().lower() in _TRUTHY:
        print("[bmv] bootstrap failed:\n" + _tb.format_exc(), file=_sys.stderr)
