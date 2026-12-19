import gzip
import io
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchvision_dump import ep_report, pd_report
from benchvision_dump.capture import eplb, metric_events
from benchvision_dump.capture.metrics_sampler import Sampler

FORMAT = ("EPLB step: %d for model %s: avg_tokens=%.2f, max_tokens=%d, "
          "balancedness=%.4f, steps until the next rearrangement: %d")
ARGS = (50, "/private/model", 8., 10, .8, 100)


class TestEP(unittest.TestCase):
    def setUp(self):
        f = tempfile.TemporaryFile()
        self.addCleanup(f.close)
        f.truncate(eplb.SIZE)
        self.h = eplb.History(f.fileno(), 'a'*16)
        self.addCleanup(self.h.buf.close)
        ctx = patch.object(eplb, '_history', self.h)
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_non_destructive_and_bounded(self):
        self.h.step(ARGS)
        cursor = self.h.snapshot()['cursor']
        self.h.step(ARGS)
        self.assertEqual(len(self.h.snapshot(cursor)['events']), 1)
        self.assertEqual(len(self.h.snapshot(0)['events']), 2)
        cursor = self.h.snapshot()['cursor']
        with patch.object(eplb, 'CAPACITY', 2):
            for _ in range(3):
                self.h.step(ARGS)
            self.assertEqual(self.h.snapshot(cursor)['lost'], 1)
            self.assertEqual(len(self.h.snapshot(cursor)['events']), 2)

    def test_formatted_and_structured_logs(self):
        observer = eplb.Observer()
        for text, args in [(FORMAT, ARGS), (FORMAT % ARGS, ()), ("broken", ()),
                           (FORMAT, (50, 'm', 0, 0, 0, 2)),
                           ("Async EPLB rearranged 2/3 layers of x in 1.23 s.", ()),
                           ("Async EPLB rearranged 3/3 layers of x in 1.23 s.", ())]:
            record = logging.LogRecord('test', logging.INFO, '', 0, text, args, None)
            self.assertTrue(observer.filter(record))
        events = self.h.snapshot(0)['events']
        self.assertEqual([x['kind'] for x in events], ['eplb','eplb','rearranged'])
        self.assertEqual(events[0]['model_id'], events[1]['model_id'])
        self.assertNotIn("private", str(events))
        self.assertEqual(events[-1]['duration_s'], 1.23)
        self.assertIsNone(metric_events.event("Rearranged experts (profile) in 3.5 s."))

    def test_only_two_boundary_requests(self):
        with tempfile.TemporaryDirectory() as root:
            sampler = Sampler([dict(role="P", url="http://localhost:8000")], directory=Path(root))
            sampler.enable_eplb()
            calls = []
            def http(req, timeout):
                if req.full_url.endswith('/metrics'):
                    return io.BytesIO(b'vllm:num_requests_running 1\n')
                calls.append(req.full_url)
                return io.BytesIO(json.dumps(self.h.snapshot(None if len(calls)==1 else 1)).encode())
            self.h.step(ARGS)
            with patch.object(sampler.opener, 'open', side_effect=http):
                sampler._sample('P0')
                self.h.step(ARGS)
                for i in range(10):
                    sampler._sample('P0')
                sampler.final_snapshot()
            info = sampler.finish('ep')
            self.assertEqual(len(calls), 2)
            self.assertTrue(calls[-1].endswith('?after=1'))
            self.assertEqual(info['events']['P0'], {'eplb':1})
            with gzip.open(Path(root)/'ep.jsonl.gz') as f:
                samples = list(map(json.loads,f))
            html, traces = ep_report.panel(samples, {'P0':'P'}, samples[0]['timestamp_unix'],
                                           pd_report.table,pd_report.distribution,pd_report.role_heading)
            self.assertIn('P50 %',html)
            self.assertEqual(traces[0]['points'][0][1:], [80,8,10,50])

    def test_restart_and_unavailable(self):
        from unittest.mock import Mock
        opener = Mock()
        cursor = eplb.Cursor('http://localhost',opener,.5)
        opener.open.return_value = io.BytesIO(json.dumps(self.h.snapshot()).encode())
        self.assertEqual(cursor.read(False)['ep_status'],'started')
        self.h.session = 'b'*16
        opener.open.return_value = io.BytesIO(json.dumps(self.h.snapshot(0)).encode())
        self.assertEqual(cursor.read(True)['ep_status'],'restarted')
        opener.open.side_effect = TimeoutError()
        self.assertEqual(cursor.read(True)['ep_status'],'unavailable')

    def test_roles_and_models(self):
        samples = [dict(timestamp_unix=1, target_id=role+'0',role=role,
                        events=[dict(kind='eplb',model_id=model,balancedness=.75,step=5,
                                     max_tokens=4,avg_tokens=3) for model in ('a','b')])
                   for role in ('P','D')]
        html, traces = ep_report.panel(samples, {}, 0, pd_report.table,
                                       pd_report.distribution,pd_report.role_heading)
        self.assertEqual([t['role'] for t in traces], ['P','P','D','D'])
        self.assertIn('ep-both',html)
        self.assertIn('P0 · a',html)
