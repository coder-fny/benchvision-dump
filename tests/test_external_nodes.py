import argparse
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from benchvision_dump import config, perfmeta, pd_report
from benchvision_dump.capture import external, external_nodes, envbaseline, pdinfo
from benchvision_dump.report_data import normalize


def parse(*args):
    parser = argparse.ArgumentParser()
    external.register(parser.add_subparsers())
    return parser.parse_args(['capture', *args])


def snapshot(key):
    base = {'MY_CUSTOM': 'old'}
    return dict(role='prefill' if key.startswith('P') else 'decode', run_id='service-'+key,
                argv=['vllm', 'serve', 'model-'+key, '--api-key', 'fake-private'],
                data_parallel_size=4, tensor_parallel_size=1, enable_expert_parallel=True,
                env_snapshot={'MY_CUSTOM': 'new-'+key, 'MY_API_KEY': 'fake-private'},
                env_baseline_id=envbaseline.digest(base), _env_baseline=base,
                launch_env=dict(baseline='install', compared=True,
                                variables={'MY_CUSTOM': dict(status='changed', lines=[2])}))


class ExternalNodes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, dict(BMV_HOME=tmp.name, BMV_METRICS='1',
                                          VLLM_PERF_PD_ENDPOINTS='', NO_PROXY='127.0.0.1',
                                          VLLM_PERF_TOKEN='test-token'))
        env.start()
        self.addCleanup(env.stop)

    def test_partial_3p1d(self):
        args = parse('--p','http://p0,http://p1', '--p','http://p2','--d','http://d')
        def fetch(url):
            return None if url.endswith('p1') else snapshot(url.split('/')[-1].upper())
        with patch.object(perfmeta,'fetch',side_effect=fetch):
            nodes, targets = external_nodes.prepare(args)
        self.assertEqual([t['target_id'] for t in targets], ['P0','P1','P2','D'])
        self.assertNotIn('launch_argv',nodes[1])
        self.assertIn('model-P2',nodes[2]['launch_argv'])
        self.assertNotIn('fake-private',json.dumps(nodes))
        m,*_ = normalize(dict(run_id='run', server=dict(instances=nodes),
                              metrics=dict(completed=1,duration=1)), [])
        self.assertEqual(pd_report.deployment(m)[0], '3P1D')
        h = pd_report.replay(m)
        self.assertIn('P1 http://p1 未记录服务启动命令', h)
        self.assertIn('复制 P2 命令', h)

    def test_router_and_config(self):
        topo = dict(prefill=[dict(host='p',port=81)],decode=[dict(host='d',port=82)])
        with patch.object(pdinfo,'fetch',return_value=topo):
            self.assertEqual(external_nodes.endpoints(parse('--router','http://proxy')),
                             [('P','http://p:81'),('D','http://d:82')])
        os.environ['VLLM_PERF_PD_ENDPOINTS']='http://d,http://p'
        with patch.object(perfmeta,'fetch',side_effect=lambda u:snapshot(u[-1].upper())):
            nodes,_=external_nodes.prepare(parse('--','true'))
            self.assertEqual([n['url'] for n in nodes],['http://p','http://d'])
        with patch.object(perfmeta,'fetch',return_value=None), self.assertRaises(ValueError):
            external_nodes.prepare(parse('--','true'))
        with self.assertRaises(ValueError):
            external_nodes.endpoints(parse('--p','http://p','--d','http://P:80/'))

    def test_local_pid_and_invalid_baseline(self):
        meta = snapshot('D')
        meta['_env_baseline']['MY_CUSTOM']='invalid'
        with patch.object(perfmeta, 'fetch', side_effect=lambda u: meta if u.endswith('d') else None), \
             patch.object(external.reproduction,'process',return_value=dict(launch_argv=['local'])):
            nodes,_ = external_nodes.prepare(parse('--p','http://p','--p-pid','123','--d','http://d'))
        self.assertEqual(nodes[0]['launch_argv'],['local'])
        self.assertIn('基线',nodes[1]['metadata_note'])
        self.assertNotIn('env_baseline_id',nodes[1])
        self.assertEqual(nodes[1]['env_snapshot']['MY_CUSTOM'],'new-D')

    def test_legacy_snapshot(self):
        meta = snapshot('D')
        del meta['launch_env'], meta['role']
        meta['argv'] += ['--kv-transfer-config', '{"kv_role":"kv_consumer"}']
        self.assertEqual(external_nodes.role_of(meta), 'D')
        node, note = external_nodes.remote_node(meta)
        self.assertFalse(note)
        self.assertEqual(node['launch_env']['variables']['MY_CUSTOM']['status'], 'changed')

    def test_actual_capture_2p2d(self):
        calls = []
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass

            def do_GET(self):
                if self.path=='/_perf_meta':
                    calls.append((self.server.key,time.time(),self.headers.get('Authorization')))
                    body=json.dumps(snapshot(self.server.key)).encode()
                elif self.path=='/metrics':
                    body=b'vllm:num_requests_running{engine="0"} 1\nvllm:request_success_total{engine="0"} 5\n'
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

        with ExitStack() as stack:
            argv = []
            for key in ('P0','P1','D0','D1'):
                server = stack.enter_context(ThreadingHTTPServer(('127.0.0.1',0),Handler))
                server.key=key
                threading.Thread(target=server.serve_forever,args=(0.05,),daemon=True).start()
                stack.callback(server.shutdown)
                argv += ['--'+key[0].lower(),'http://127.0.0.1:'+str(server.server_port)]
            result=self.root/'result.json'
            code='import time,sys;time.sleep(1.1);open(sys.argv[1],"w").write(\'{"completed":1,"duration":1,"input_lens":[5],"output_lens":[2]}\')'
            rc=external.run(parse(*argv,'--result',str(result),'--',sys.executable,'-c',code,str(result)))
            self.assertEqual(rc,0)
        record=json.loads(next(config.runs_dir().glob('capture-*.json')).read_text())
        self.assertEqual(sorted(x[0] for x in calls),['D0','D1','P0','P1'])
        self.assertTrue(all(t<record['started_epoch'] and auth=='Bearer test-token' for _,t,auth in calls))
        self.assertEqual(set(record['metrics_timeseries']['summary']),{'P0','P1','D0','D1'})
        path=next(self.root.rglob('*.html'))
        report=path.read_text()
        from benchvision_dump.hub.replay_diff import extract, panel
        fields = extract(panel(path))
        self.assertEqual(fields['D1 · 环境变量', 'MY_CUSTOM'], 'new-D1')
        self.assertIn('2P2D',report)
        self.assertIn('DP4 × TP1 × EP',report)
        self.assertNotIn('fake-private',report)
        for key in ('P0','P1','D0','D1'):
            self.assertIn('安装环境差异 · '+key,report)
            self.assertIn('export MY_CUSTOM=new-'+key,report)
            self.assertIn('vllm serve model-'+key,report)
