"""Observe a child from outside its timed workload."""
import json
import os
from pathlib import Path
import platform
import subprocess
import time
import threading
import uuid
from urllib.parse import urlsplit

from .. import config
from . import DEFAULT_INTERVAL_MS, DEFAULT_TIMEOUT_MS, metrics_process, reproduction


def register(sub):
    import argparse
    p = sub.add_parser('capture',help='从独立进程采集原始压测命令')
    for role in ('p','d'):
        p.add_argument('--'+role,required=True)
        p.add_argument('--'+role+'-pid',type=int)
        p.add_argument('--'+role+'-log')
    p.add_argument('--scripts',action='store_true')
    p.add_argument('--include-script', action='append', default=[],
                   help='已被 exec 替换的启动或编排脚本，可重复提供')
    p.add_argument('--simulation',action='store_true')
    p.add_argument('--npu',action='store_true')
    p.add_argument('--engines',type=int)
    p.add_argument('--result',type=Path)
    p.add_argument('cmd',nargs=argparse.REMAINDER)
    p.set_defaults(func=run)


def run(args):
    cmd = args.cmd[1:] if args.cmd[:1]==['--'] else args.cmd
    if args.engines is not None and not 1 <= args.engines <= 4096:
        raise ValueError('引擎数量必须在 1 到 4096 之间')
    if not cmd or (args.result and args.result.exists()):
        raise ValueError('需要压测命令，结果文件必须为新文件')
    rid = 'capture-'+uuid.uuid4().hex
    nodes, targets = [], []
    for role in 'PD':
        name = role.lower()
        url = getattr(args,name)
        addr = urlsplit(url)
        if addr.scheme not in ('http','https') or not addr.hostname or addr.username is not None or addr.query or addr.fragment:
            raise ValueError('需要无凭据的 HTTP(S) 地址')
        pid = getattr(args,name+'_pid')
        node = reproduction.process(pid,args.scripts)
        if args.scripts and pid and not node.get('unavailable'):
            reproduction.add_parent(node, pid)
        nodes.append(dict(node,role=role,pid=pid,url=url))
        target = dict(role=role,target_id=role,url=url)
        if pid and Path('/proc', str(pid), 'stat').exists():
            target['pid']=pid
        if args.engines:
            target['engine_ids']=list(range(args.engines))
        targets.append(target)
        log = getattr(args,name+'_log')
        if log:
            targets.append(dict(kind='log',role=role,target_id=role+'_log',path=log))
    if args.npu:
        targets.append(dict(kind='npu',target_id='local_npu'))
    settings = dict(interval_ms=DEFAULT_INTERVAL_MS,timeout_ms=DEFAULT_TIMEOUT_MS,targets=targets)
    child_env = dict(os.environ, BMV_DISABLE='1')
    record = dict(id=rid,run_id=rid,schema='bvd.external.1',server=dict(instances=nodes),
                  reproduction=dict(reproduction.snapshot(cmd,env=child_env,scripts=args.scripts),
                                    provenance='submitted argv'),
                  simulation=args.simulation,runtime=platform.platform(),telemetry=settings,
                  model_config=nodes[0].get('model_config',{}))
    reproduction.add_launchers(record['reproduction'], args.include_script)
    cfg = config.home_dir()/(rid+'.json')
    config.atomic_write_json(cfg,settings)
    old = os.environ.get('BMV_METRICS_CONFIG')
    try:
        os.environ['BMV_METRICS_CONFIG']=str(cfg.resolve())
        sampler=metrics_process.launch(None,None)
    finally:
        if old is None:
            os.environ.pop('BMV_METRICS_CONFIG',None)
        else:
            os.environ['BMV_METRICS_CONFIG']=old
        # The worker opens this file asynchronously.
    if not sampler:
        cfg.unlink(missing_ok=True)
        raise RuntimeError('采集未启用')
    try:
        time.sleep(2)
        if sampler.proc.poll() is not None:
            raise RuntimeError('采集进程未就绪')
        record['started_epoch']=time.time()
        observed = {}

        def observe():
            import resource
            start = time.thread_time()
            before = resource.getrusage(resource.RUSAGE_CHILDREN)
            try:
                observed['processes'] = reproduction.observe_child(proc, args.scripts)
            except Exception as exc:
                observed['error'] = type(exc).__name__
            finally:
                after = resource.getrusage(resource.RUSAGE_CHILDREN)
                observed['cpu_seconds'] = time.thread_time() - start
                observed['helper_cpu_seconds'] = max(0, after.ru_utime + after.ru_stime
                                                      - before.ru_utime - before.ru_stime)

        with subprocess.Popen(cmd, env=child_env) as proc:
            record['reproduction']['pid'] = proc.pid
            observer = threading.Thread(target=observe, daemon=True)
            try:
                observer.start()
            except RuntimeError:
                observed['error'] = 'observer unavailable'
            rc = proc.wait()
        record.update(exit_code=rc,ended_epoch=time.time(),status='ok' if rc==0 else 'failed')
    finally:
        info=sampler.finish(rid)
        cfg.unlink(missing_ok=True)
    if observer.is_alive():
        observer.join(timeout=1.5)
    record['process_observation'] = dict(observed) if not observer.is_alive() else {'error':'timeout'}
    if info and info.get('path'):
        record['metrics_timeseries']=info
    else:
        record['metrics_collection_error']=info
    if args.result:
        try:
            result=json.loads(reproduction.read_small(args.result,128*1024*1024))
            keys=('client','requests','seconds','start_unix')
            if isinstance(result,dict) and all(k in result for k in keys):
                record.update({k:result[k] for k in keys},schema='bvd.pd.1')
            elif isinstance(result,dict) and 'completed' in result and 'duration' in result:
                from .recorder import split_result, REQUEST_ARRAYS
                conf, metrics, extra = split_result(result)
                metrics.update({k:extra[k] for k in REQUEST_ARRAYS if k in extra})
                record.update(config=conf, metrics=metrics)
            else:
                record['result_error']='unsupported result format'
        except (ValueError,OSError) as exc:
            record['result_error']=type(exc).__name__
    config.atomic_write_json(config.runs_dir()/(rid+'.json'),record)
    from ..auto_report import publish
    publish(record)
    print(rid, record.get('result_error',''),record.get('metrics_collection_error',''))
    return rc or int('metrics_collection_error' in record or 'result_error' in record)
