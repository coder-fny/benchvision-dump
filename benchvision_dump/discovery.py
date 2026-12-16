"""Translate observed vLLM gauges and router membership into an Observer plan."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from . import perfmeta
from .capture import pdinfo

_GAUGE = re.compile(r'^vllm:(num_requests_running|num_requests_waiting|kv_cache_usage_perc)\{(.*)\}\s+\S+')
_ENGINE = re.compile(r'(?:^|,)\s*engine="([0-9]+)"\s*(?:,|$)')
_ROLES = {"prefill": "P", "decode": "D"}
MAX_TARGETS = 32


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def engine_ids(text):
    """Do not silently drop an engine if one of its required gauges is absent."""
    observed = {}
    for line in text.splitlines():
        gauge = _GAUGE.match(line)
        if gauge:
            label = _ENGINE.search(gauge[2])
            if not label:
                return []
            observed.setdefault(label[1], set()).add(gauge[1])
    if any(len(gauges) < 3 for gauges in observed.values()):
        return []
    return sorted(observed, key=int)


def _probe(url):
    try:
        with build_opener(_NoRedirect).open(url, timeout=1) as response:
            data = response.read(8 * 1024 * 1024 + 1)
        if len(data) <= 8 * 1024 * 1024:
            return engine_ids(data.decode("utf-8"))
    except (OSError, ValueError):
        pass
    return []


def _members(base, meta, router):
    instances = meta.get("instances") or []
    explicit = perfmeta.pd_endpoints()
    if explicit:
        if len(explicit) != len(instances):
            return []
        return [(_ROLES.get(m.get("role")), url) for m, url in zip(instances, explicit)]
    if router and any(router.get(role) for role in _ROLES):
        return [(short, pdinfo.instance_url(m, base)) for role, short in _ROLES.items()
                for m in router.get(role, [])]
    if (router or meta.get("role") == "pd_aggregate" or len(instances) > 1
            or meta.get("topology_mode") == "pd_disaggregated"):
        return [(_ROLES.get(m.get("role")), pdinfo.instance_url(m, base)) for m in instances]
    role = meta.get("role") or (instances[0].get("role") if instances else None)
    return [(_ROLES.get(role, "single"), base)]


def discover(base, meta=None, router=None):
    members = _members(base, meta or {}, router)
    expected = (router or {}).get("expected")
    if expected and any(sum(r == short for r, _ in members) != expected.get(role, 0)
                        for role, short in _ROLES.items()):
        raise ValueError("路由公布的 P/D 数量与实例地址不一致")
    if not 0 < len(members) <= MAX_TARGETS or any(not r for r, _ in members):
        raise ValueError("无法确认 P/D 实例地址和角色，请检查路由或提供手动配置")
    urls = [url.rstrip("/") + "/metrics" for _, url in members]
    for url in urls:
        u = urlsplit(url)
        if u.scheme not in ("http", "https") or not u.hostname or u.username is not None or u.query or u.fragment:
            raise ValueError("无法安全读取指标地址")
    if len(set(urls)) != len(urls):
        raise ValueError("发现重复的采集地址，无法区分实例")
    with ThreadPoolExecutor(max_workers=8) as pool:
        engines = list(pool.map(_probe, urls))
    counts, targets = {}, []
    for (role, _), url, ids in zip(members, urls, engines):
        index = counts.get(role, 0)
        counts[role] = index + 1
        name = f"{role}{index}"
        if not ids:
            raise ValueError(f"{name} 的 /metrics 不可用或缺少带 engine 标签的运行数、等待数、KV 使用率")
        targets.append(dict(target_id=name, instance_id=name, role="D" if role == "single" else role,
                            url=url, engine_ids=ids))
    if "single" in counts:
        label = "单服务端点（D 表示整机）"
        scenario = "single"
    else:
        label = f"{counts.get('P', 0)}P{counts.get('D', 0)}D"
        scenario = "real_pd"
    return dict(capture=dict(scenario_kind=scenario, interval_ms=1000, timeout_ms=1000,
                             duration_ms=7200000, requirements={"identity": {"required": False}},
                             targets=targets),
                report={"title": "BenchVision · " + label},
                discovery=f"{label} · {sum(map(len, engines))} 个 Engine")
