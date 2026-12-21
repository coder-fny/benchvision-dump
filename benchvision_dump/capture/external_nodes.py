"""Resolve external capture targets and collect launch metadata before timing."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
from urllib.parse import urlsplit

from .. import perfmeta
from . import detector, envbaseline, envpolicy, pdinfo, reproduction
from .metrics_sampler import _origin, instance_url

ROLES = {'prefill': 'P', 'decode': 'D', 'p': 'P', 'd': 'D',
         'kv_producer': 'P', 'kv_consumer': 'D'}


def role_of(meta):
    for role in (meta.get('role'), meta.get('kv_role'), perfmeta._role_from_snapshot(meta)):
        if str(role).lower() in ROLES:
            return ROLES[str(role).lower()]
    argv = envpolicy.launch_argv(meta.get('argv') or meta.get('launch_argv'))
    return ROLES.get(detector.server_target(argv).get('role'))


def endpoints(args):
    """Keep explicit labels even if an older server has no metadata."""
    pairs = []
    router = getattr(args, 'router', None)
    if args.p or args.d:
        if router or not (args.p and args.d):
            raise ValueError('请同时指定 --p 和 --d，或单独使用 --router')
        for side in 'PD':
            values = getattr(args, side.lower())
            for value in ([values] if isinstance(values, str) else values):
                pairs.extend((side, u.strip()) for u in value.split(','))
    elif router:
        base = _origin(router)
        topo = pdinfo.fetch(base) or {}
        for role in ('prefill', 'decode'):
            members = topo.get(role, [])
            if len(members) != (topo.get('expected') or {}).get(role, len(members)):
                raise ValueError('路由返回的节点数量不一致，请显式指定 --p 和 --d')
            pairs.extend((ROLES[role], instance_url(m, base)) for m in members)
    else:
        pairs = [(None, url) for url in perfmeta.pd_endpoints()]
    if not pairs:
        raise ValueError('没有发现节点，请指定 --p 和 --d、--router 或 VLLM_PERF_PD_ENDPOINTS')
    urls = {}
    for side, url in pairs:
        origin = _origin(url)
        addr = urlsplit(origin)
        key = (addr.scheme, addr.hostname, addr.port or (443 if addr.scheme == 'https' else 80))
        if key in urls:
            raise ValueError('重复的服务地址：'+origin)
        urls[key] = (side, origin)
    if len(urls) > 32:
        raise ValueError('最多支持 32 个采集目标')
    return list(urls.values())


def remote_node(meta):
    """Keep only known fields. Never persist the full server response."""
    if not meta or meta.get('instances') or meta.get('ready') is False:
        return {}, '未获得单实例 /_perf_meta'
    try:
        summary = perfmeta.instance_summary(meta)
        fields = ('run_id', 'launch_argv', 'env_snapshot', 'data_parallel_size',
                  'tensor_parallel_size', 'pipeline_parallel_size', 'vllm_version',
                  'vllm_commit', 'host_ip', 'port', 'kv_role', 'kv_connector')
        node = {k: summary[k] for k in fields if summary.get(k) is not None}
        if not isinstance(node.get('run_id'), str):
            node.pop('run_id', None)
        model_config = meta.get('model_config')
        if isinstance(model_config, dict) and isinstance(model_config.get('architectures'), list):
            node['model_config'] = {'architectures': [v for v in model_config['architectures']
                                                      if isinstance(v, str)]}
        node['enable_expert_parallel'] = meta.get('enable_expert_parallel') is True
        env = node.setdefault('env_snapshot', {})
        for key in list(env):
            if key.startswith('BMV_OBS_'):
                del env[key]
        repro = meta.get('reproduction') or {}
        if isinstance(repro, dict):
            if not node.get('launch_argv'):
                node['launch_argv'] = envpolicy.launch_argv(repro.get('launch_argv'))
            if isinstance(repro.get('cwd'), str):
                node['cwd'] = repro['cwd']
        node['provenance'] = '服务端 /_perf_meta'
    except (ValueError, TypeError, AttributeError, KeyError):
        return {}, '服务元数据格式异常'
    info = summary.get('launch_env')
    if isinstance(info, dict):
        variables = {}
        declarations = info.get('variables')
        if not isinstance(declarations, dict):
            declarations = {}
        for key, item in declarations.items():
            if not re.fullmatch(r'[A-Za-z_]\w*', key) or key.startswith('BMV_OBS_'):
                continue
            if isinstance(item, dict) and item.get('status') in (
                    'added', 'removed', 'changed', 'same', 'absent', 'present', 'unset_declared'):
                lines = item.get('lines')
                variables[key] = dict(status=item['status'], lines=[
                    n for n in lines if type(n) is int] if isinstance(lines, list) else [])
        node['launch_env'] = dict(variables=variables, **{
            k: info[k] for k in ('script', 'origin', 'baseline', 'compared')
            if isinstance(info.get(k), str) or (k == 'compared' and isinstance(info.get(k), bool))})
    if 'env_baseline_id' in summary and isinstance(meta.get('env_snapshot'), dict):
        try:
            ref = summary['env_baseline_id']
            base = envbaseline.validate(ref, summary['_env_baseline'])
            node = envbaseline.compact(dict(node, env_baseline_id=ref, _env_baseline=base))
            # Older servers can return both snapshots without script annotations.
            launch = node.setdefault('launch_env', {'variables': {}})
            launch.setdefault('baseline', 'manual')
            launch['compared'] = True
            for status, keys in node['env_delta'].items():
                for key in keys:
                    launch['variables'].setdefault(key, dict(status=status, lines=[]))
        except (OSError, ValueError, TypeError):
            node.get('launch_env', {}).pop('baseline', None)
            return node, '环境基线校验或保存失败'
    if not node.get('launch_argv'):
        return node, '服务未提供启动参数'
    if 'env_delta' not in node:
        return node, '未取得环境基线，无法比较启动前后的环境'
    return node, ''


def prepare(args):
    pairs = endpoints(args)
    # Keep responses associated with their original URL even when a member times out.
    with ThreadPoolExecutor(max_workers=min(8, len(pairs))) as pool:
        snapshots = list(pool.map(perfmeta.fetch, [url for _, url in pairs]))
    grouped = {'P': [], 'D': []}
    for (side, url), meta in zip(pairs, snapshots):
        detected = role_of(meta or {})
        if side and detected and side != detected:
            raise ValueError(url+' 的服务角色与指定的 P/D 不一致')
        if not (side or detected):
            raise ValueError(url+' 无法识别角色，请用 --p 和 --d 明确指定各节点')
        grouped[side or detected].append((url, meta))
    if not all(grouped.values()):
        raise ValueError('需要至少一个 P 和一个 D，请检查路由或显式指定 --p 和 --d')

    nodes, targets = [], []
    for side, members in grouped.items():
        name = side.lower()
        def options(suffix):
            values = getattr(args, name+suffix)
            if not values:
                return [None]*len(members)
            values = values if isinstance(values, list) else [values]
            if len(values) != len(members):
                raise ValueError('--'+name+suffix.replace('_','-')+' 数量必须与该角色节点数一致')
            return values

        pids, logs = options('_pid'), options('_log')
        for i, (url, meta) in enumerate(members):
            key = side if len(members) == 1 else side+str(i)
            node, note = remote_node(meta)
            pid = pids[i]
            target = dict(role=side, target_id=key, url=url)
            if pid:
                local = reproduction.process(pid, args.scripts)
                if not local.get('unavailable'):
                    if args.scripts:
                        reproduction.add_parent(local, pid)
                    if not node.get('launch_argv'):
                        if 'env_delta' in node:
                            node.update({k:v for k,v in local.items() if k != 'env_snapshot'})
                        else:
                            node.update(local)
                        note = ''
                    else:
                        for field in ('scripts', 'cwd', 'model_config'):
                            if field in local:
                                node.setdefault(field, local[field])
                    if Path('/proc', str(pid), 'stat').exists():
                        target['pid'] = pid
            nodes.append(dict(node, role=side, target_id=key, pid=pid, url=url, metadata_note=note))
            if args.engines:
                target['engine_ids'] = list(range(args.engines))
            targets.append(target)
            if logs[i]:
                targets.append(dict(kind='log', role=side, target_id=key+'_log', path=logs[i]))
    if args.npu:
        targets.append(dict(kind='npu', target_id='local_npu'))
    if len(targets) > 32:
        raise ValueError('服务、日志与 NPU 采集目标合计不能超过 32 个')
    return nodes, targets
