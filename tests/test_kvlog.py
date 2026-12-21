import gzip
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from benchvision_dump import kv_reads, pd_report
from benchvision_dump.capture import kvlog, eplb
from benchvision_dump.capture.metrics_sampler import Sampler

LINE = (b'(Worker_DP8_EP8 pid=2) INFO 12-21 03:24:03 [pull_worker.py:1453] '
        b'KV cache transfer for requests [private] took 6.52 ms (123 ranges, 4096 bytes). local_ip host\n')


class TestKVLog(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.files = [self.root / d / 'server.log' for d in ('head','worker')]
        for f in self.files:
            f.parent.mkdir()
            f.write_bytes(LINE)

    def test_discovery_and_boundaries(self):
        head, worker = self.files
        with patch('pathlib.Path.stat', return_value=head.stat()), patch('os.readlink', return_value=str(head)):
            found = list(kvlog.sources())
        self.assertEqual(found,self.files)
        mark = kvlog.boundary(b'secret','start',found)['cursor']
        self.assertNotIn('server.log', mark)
        head.write_bytes(LINE + LINE.replace(b'DP8', b'DP1'))
        worker.write_bytes(LINE * 2)
        self.assertEqual(kvlog.boundary(b'wrong',mark,found),{})
        result = kvlog.decode(kvlog.boundary(b'secret',mark,found))
        self.assertEqual([e['engine'] for e in result['events']],['1','8'])
        self.assertNotIn('private',str(result))
        worker.write_bytes(b'')
        self.assertEqual(kvlog.boundary(b'secret',mark,found)['status'],'rotated')

    def test_bounds_and_missing_files(self):
        self.assertEqual(kvlog.snapshot([])['status'],'no_file')
        mark = kvlog.snapshot(self.files)['cursor']
        self.files[0].write_bytes(LINE*3)
        with patch.object(kvlog,'MAX_BYTES',1):
            self.assertEqual(kvlog.snapshot(self.files,mark)['status'],'limit')
        with patch.object(kvlog,'MAX_EVENTS',1):
            self.assertEqual(kvlog.snapshot(self.files,mark)['status'],'limit')

    def test_boundary_transport_and_report(self):
        sampler = Sampler([dict(role='D',url='http://localhost:8000',target_id='D3')],directory=self.root)
        sampler.enable_eplb()
        calls = []
        def http(req, timeout):
            if req.full_url.endswith('/metrics'):
                return io.BytesIO(b'vllm:num_requests_running{engine="0"} 2\n')
            calls.append(req.full_url)
            q = parse_qs(urlsplit(req.full_url).query)
            return io.BytesIO(json.dumps(eplb.snapshot(0 if 'after' in q else None,q['kv'][0])).encode())
        with tempfile.TemporaryFile() as f:
            f.truncate(eplb.SIZE)
            history = eplb.History(f.fileno(),'a'*16)
            history.buf[-32:]=b'x'*32
            with patch.object(eplb,'_history',history),patch.object(kvlog,'sources',return_value=self.files), \
                    patch.object(sampler.opener,'open',side_effect=http):
                sampler._sample('D3')
                self.files[0].write_bytes(LINE*2)
                for _ in range(5):
                    sampler._sample('D3')
                self.assertEqual(len(calls),1)
                sampler.final_snapshot()
                self.assertEqual(len(calls),2)
            history.buf.close()
        summary = sampler.finish('case')
        self.assertEqual(summary['events']['D3']['mooncake_read'],1)
        with gzip.open(self.root/'case.jsonl.gz') as f:
            samples=[json.loads(line) for line in f]
        self.assertIn('fetch_ms',samples[0])
        reads=kv_reads.collect(samples,{})
        self.assertEqual(len(reads),1)
        self.assertNotIn('private',str(samples))
        panel=kv_reads.panel(reads,2,pd_report.table,pd_report.distribution)
        self.assertIn('6.52',panel)
        self.assertIn('D3',panel)

    def test_explicit_and_multi_target(self):
        sampler=Sampler([dict(role='D',url='http://localhost:8000'),
                         dict(role='D',kind='log',path=str(self.files[0]))],directory=self.root)
        sampler.enable_eplb()
        self.assertFalse(sampler.ep)
        sampler.finish()
        samples=[dict(target_id=t,role=t[0],events=[kvlog.event(LINE.decode())])
                 for t in ('D_log','D3','P0')]
        self.assertEqual(len(kv_reads.collect(samples,{})),2)
