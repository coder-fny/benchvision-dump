"""Post-run offline report publishing, shared by the hook and bvd capture."""
from datetime import datetime
import math
import os
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace

from . import config


def _slug(value, limit=42):
    return re.sub(r'[^\w.-]+', '-', str(value)).strip('._-').encode()[:limit].decode(errors='ignore')


def _arg(argv, *flags):
    for i, arg in enumerate(argv):
        key, sep, value = arg.partition('=')
        if key in flags:
            return value if sep else (argv[i+1] if i+1 < len(argv) else None)


def summary(record):
    opt = record.get('client') or {}
    cfg = record.get('config') or {}
    metrics = record.get('metrics') or {}
    argv = record.get('argv') or (record.get('reproduction') or {}).get('launch_argv', [])
    model = opt.get('model') or cfg.get('model_id') or cfg.get('served_model_name') or _arg(argv,'--model')
    rows = record.get('requests') or []
    seconds = record.get('seconds') or metrics.get('duration')
    done = sum('error' not in row for row in rows) if rows else metrics.get('completed')
    qps = metrics.get('request_throughput', metrics.get('requests_per_second'))
    if qps is None and isinstance(done,(float,int)) and isinstance(seconds,(float,int)) and seconds>0:
        qps = done/seconds
    return dict(model=model, qps=qps, done=done, seconds=seconds,
                count=opt.get('count') or cfg.get('num_prompts') or _arg(argv,'--num-prompts'),
                concurrency=opt.get('concurrency') or cfg.get('max_concurrency') or _arg(argv,'--max-concurrency'),
                rr=opt.get('rr') or cfg.get('request_rate') or _arg(argv,'--request-rate'))


def filename(record):
    from .pd_report import deployment_nodes, parallel_strategy
    fields = summary(record)
    stamp = record.get('start_unix') or record.get('started_epoch')
    if stamp:
        start = datetime.fromtimestamp(stamp)
    else:
        raw = record.get('started_at') or record.get('captured_at')
        start = datetime.fromisoformat(raw) if raw else datetime.now()
    parts = [start.strftime('%Y%m%d-%H%M%S')]
    if record.get('simulation'):
        parts.append('sim')
    if fields['model']:
        parts.append(_slug(Path(str(fields['model'])).name))
    nodes = deployment_nodes(record)
    if any(nodes.values()):
        parts.append(''.join(f'{len(group)}{role}' for role,group in nodes.items() if group))
        strategies = {}
        for role, group in nodes.items():
            values = {parallel_strategy(n) for n in group}
            if values:
                strategies[role] = next(iter(values)) if len(values)==1 else 'mixed'
        if len(strategies)==2 and strategies['P']==strategies['D']:
            strategies = {'':strategies['P']}
        for role, value in strategies.items():
            if value:
                parts.append((role+'-' if role else '')+_slug(value.replace(' × ','-').replace(' 已开启',''),24))
    elif record.get('topology_mode'):
        parts.append(_slug(record['topology_mode'],16))
        for node in (record.get('server') or {}).get('instances',[])[:1]:
            strategy = parallel_strategy(node)
            if strategy:
                parts.append(_slug(strategy.replace(' × ','-').replace(' 已开启',''),24))
    for key, label in [('count','N'),('concurrency','C'),('rr','RR')]:
        if fields[key] is not None:
            parts.append(label+_slug(fields[key],12))
    qps = fields['qps']
    if isinstance(qps,(int,float)) and math.isfinite(qps):
        parts.append(f'QPS{qps:.3f}'[:20])
    if record.get('status') in ('failed','partial','interrupted'):
        parts.append(record['status'])
    rid = record.get('id') or record['run_id']
    full = re.search(r'(?:^|[_-])([0-9a-fA-F]{32})$', rid)
    suffix = full[1] if full else _slug(rid.split('_')[-1])[-12:]
    # Keep the identity intact even when human-readable labels are long.
    prefix = '_'.join(x for x in parts if x)
    end = '_'+suffix+'.html'
    return prefix.encode()[:255-len(end.encode())].decode(errors='ignore')+end


def publish(record, *, archived=True):
    """Keep failures isolated from the workload and never publish a partial HTML."""
    import sys
    try:
        from .export import export_runs
        from .pd_report import render
        rid = record.get('id') or record['run_id']
        if not re.fullmatch(r'[\w.-]+',rid):
            raise ValueError('invalid run ID')
        directory = config.home_dir()/'reports'
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        dest = directory/filename(record)
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            archive = Path(tmp)/'run.zip'
            if archived:
                export_runs(SimpleNamespace(run_id=[rid], output=archive), quiet=True)
            else:
                # Client-only reports do not enter the validated server archive.
                import json, zipfile
                with zipfile.ZipFile(archive,'x',zipfile.ZIP_DEFLATED) as z:
                    z.writestr(f'runs/{rid}.json',json.dumps(record,ensure_ascii=False))
            output = Path(tmp)/'report.html'
            render(SimpleNamespace(archive=archive,output=output))
            output.chmod(0o600)
            os.replace(output,dest)
    except Exception as exc:
        print(f'BenchVision HTML 生成失败 ({type(exc).__name__}): {exc}',file=sys.stderr)
        return None
    print(f'BenchVision HTML: {dest.absolute()}',file=sys.stderr)
    return dest
