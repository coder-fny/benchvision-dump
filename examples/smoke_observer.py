"""Run with BenchVision installed. No vLLM, GPU, or external network needed."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Endpoint(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.endswith('/_perf_meta'):
            role = 'prefill' if self.path.startswith('/P/') else 'decode'
            data = dict(role=role, ready=True, run_id='service-'+role, model='Demo-32B',
                        argv=['vllm','serve','Demo-32B','-tp','4' if role=='prefill' else '8',
                              '--api-key','SECRET_TEST'],
                        env_snapshot={'HCCL_BUFFSIZE':'200','HF_TOKEN':'SECRET_TEST'},
                        vllm_commit='demo-commit',runtime_environment={
                            'cards':[{'name':'Ascend (模拟)'}], 'cann_version':'模拟版本'})
            text = json.dumps(data)
        elif self.path.endswith('/metrics'):
            n = int((time.monotonic()-start)*10)
            busy = [1,2,4,6,3,2,4,1][(n+int(self.path.startswith('/D')))%8]
            metrics = dict(num_requests_running=busy,num_requests_waiting=max(0,busy-3),
                           kv_cache_usage_perc=0.15+busy/10,generation_tokens_total=n*50,
                           prefix_cache_queries_total=n*20,prefix_cache_hits_total=n*12,
                           num_preemptions_total=0)
            text = ''.join(f'vllm:{k}{{engine="0"}} {v}\n' for k,v in metrics.items())
            text += f'vllm:request_success_total{{engine="0",finished_reason="stop"}} {n}\n'
        else:
            self.send_error(404)
            return
        if self.path == '/D/metrics':
            # Test fixture only. Never emit these values for real runs.
            for layer,ratio in enumerate([1.1,1.2+busy/10,1.3,1.05]):
                for phase,v in [('current',ratio),('update',1+(ratio-1)/2)]:
                    text += f'eplb:expert_hotness:imbalance{{rank="0",phase="{phase}",layer="{layer}"}} {v}\n'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self,*args):
        pass


def test(tmp):
    base = f'http://127.0.0.1:{server.server_port}'
    config = json.loads((Path(__file__).resolve().parents[1]/'observer-config.json').read_text())
    config['report'].update(data_kind='simulated',title='BenchVision · 模拟 P/D 压测')
    config['capture'].update(interval_ms=200,timeout_ms=200,scenario_kind='simulated_pd')
    for i,t in enumerate(config['capture']['targets']):
        t['url']=base+'/'+t['role']+'/metrics'
        proc=dict(pid=100+i,start_ticks=42)
        identity=dict(schema_version='capture.identity.v1',host_boot_id='test',exporter=proc,
                      engines={'0':proc})
        t['identity_command']=[sys.executable,'-c',f'print({json.dumps(identity)!r})']
    worker = tmp/'eplb.log'
    worker.touch()
    config['capture']['eplb_logs']=[dict(target_id='P0',path=str(worker))]
    for target in config['capture']['targets']:
        script = tmp/(target['target_id']+'.sh')
        script.write_text('#!/bin/bash\n# PRIVATE_ORIGINAL_'+target['target_id']+'\n')
        target['launch_script']=str(script)
    path=tmp/'config.json'
    path.write_text(json.dumps(config))
    env=dict(os.environ,no_proxy='127.0.0.1',NO_PROXY='127.0.0.1',BMV_HOME=str(tmp/'home'),BMV_OBSERVER_CONFIG=str(path),
             VLLM_PERF_PD_ENDPOINTS=base+'/P,'+base+'/D',BMV_DEBUG='1')
    cmd=tmp/'vllm'
    cmd.write_text("""import json,sys,time,pathlib
assert '--save-detailed' in sys.argv and '--save-result' in sys.argv
for step in range(11):
    time.sleep(.2)
    ratio=[.91,.85,.76,.64,.81,.92,.94,.87,.89,.95,.97][step]
    with open("eplb.log","a") as f:
        print(f"EPLB step: {step} for model Demo-MoE: avg_tokens={ratio*100:.2f}, max_tokens=100, balancedness={ratio:.4f},",file=f)
name=sys.argv[sys.argv.index('--result-filename')+1]
folder=sys.argv[sys.argv.index('--result-dir')+1] if '--result-dir' in sys.argv else '.'
data=dict(model_id='Demo-32B',duration=2.2,num_prompts=3,completed=3,failed=0,
          max_concurrency=2,request_rate=2,request_throughput=3/2.2,output_throughput=30/2.2,
          total_input_tokens=1536,total_output_tokens=30,total_token_throughput=1566/2.2,
          latencies=[.5,.6,.7],start_times=[0,.5,1],input_lens=[512]*3,output_lens=[10]*3,
          ttfts=[.1,.12,.14],errors=['']*3,mean_ttft_ms=120,median_ttft_ms=120,p99_ttft_ms=139.6,
          mean_tpot_ms=53.33,median_tpot_ms=53.33,p99_tpot_ms=62.04,
          mean_itl_ms=53.33,median_itl_ms=53.33,p99_itl_ms=62.22)
(pathlib.Path(folder)/name).write_text(json.dumps(data))
""")
    subprocess.run([sys.executable,str(cmd),'bench','serve','--base-url',base,
                    '--random-input-len','512'],cwd=tmp,env=env,check=True,timeout=90)
    run,=(tmp/'benchmark-output').iterdir()
    report=run/'report/report.html'
    if not report.exists():
        print((run/'report-build.log').read_text()[-1200:])
    html=report.read_text()
    archive=json.loads((tmp/'home/runs'/f'{run.name}.json').read_text())
    client_env = json.loads((run/'benchvision.json').read_text())['environment']
    assert client_env and archive['environments'][archive['benchmark_environment_ref']] == client_env
    assert 'BenchVision · 客户端环境' not in html
    assert archive['validity']=='ok'
    assert archive['id']==run.name and len(archive['server']['instances'])==2
    for value in [run.name,'capture_complete','demo-commit','HCCL_BUFFSIZE','random_input_len',
                  'tensor-parallel-size','bt-samples','模拟 P/D','service-prefill','service-decode']:
        assert value in html,value
    assert 'SECRET_TEST' not in html and str(tmp) not in html
    eplb=json.loads((report.parent/'eplb.json').read_text())
    log,metric=eplb['series']
    assert log['target']=='P0' and min(p['balancedness'] for p in log['points'])==.64
    assert metric['target']=='D0' and len(metric['points'])>=2
    assert all(len(p['layers'])==4 and p['current_max']>p['update_max'] for p in metric['points'])
    assert 'id="bv-summary"' not in html and 'id="eplb"' in html
    assert html.index('服务端专项指标') < html.index('专家负载均衡度') < html.index('id="server-estimates"')
    # Check the browser hooks in the final offline HTML.
    assert html.count('id="cap-copy"') == 1 and '复制全部参数' in html
    assert html.count('class="capture-box"') == 1
    assert '"P / P0",' not in html and '"D / D0",' not in html
    assert "BenchVision · prefill #" in html and "BenchVision · decode #" in html
    assert 'PRIVATE_ORIGINAL_' not in html
    for key in ('P0','D0'):
        assert (run/'launch-scripts/source'/(key+'.sh')).read_bytes() == (tmp/(key+'.sh')).read_bytes()
        script, = (report.parent/'launch-scripts').glob(key[0]+'-server-*.sh')
        assert 'vllm serve' in script.read_text() and 'SECRET_TEST' not in script.read_text()
    assert html.count('id="bv-timeline"') == 1
    assert html.index('静态参数与采集质量') < html.index('id="bv-timeline"') < html.index('id="server-metrics"')
    assert '多图联动' in html and '逐 Engine 采样明细' in html
    assert '原始时序图与采样明细' not in html and 'id="cap-plot"' not in html
    for hook in ('bvDisplay.snapshotTick(',
                 'bvDisplay.group(', 'bvDisplay.duration('):
        assert hook in html, hook
    assert 'bv-wide' not in html
    shutil.copy(report,'sample.html')


with tempfile.TemporaryDirectory() as folder, ThreadingHTTPServer(('127.0.0.1',0),Endpoint) as server:
    start=time.monotonic()
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        test(Path(folder))
    finally:
        server.shutdown()
