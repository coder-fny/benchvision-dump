import base64
import gzip
import json
import re
import unittest

from benchvision_dump import report_storage


class StorageTest(unittest.TestCase):
    def test_large_record(self):
        obj = {"itls": ["</script>"] * 40000}
        html = report_storage.record("客户端原始结果", obj)
        self.assertIn("download-json", html)
        body = html.split('octet-stream">')[1].split('</script>')[0]
        self.assertEqual(json.loads(gzip.decompress(base64.b64decode(body))), obj)

    def test_group_by_metric(self):
        flat = [[0, 1]] * 50001
        raw = {"P": {'test / metric{engine="0"}': flat,
                     'test / metric{engine="1"}': flat + [[1, 2]]}}
        output = report_storage.scripts({}, [[], {}, 1, raw, [], {}], "")
        index = json.JSONDecoder().raw_decode(output.split("const payload=")[1])[0][3]["P"]
        self.assertEqual([s["varies"] for s in index.values()], [False, True])
        block, = re.findall('id="series-0">([^<]+)', output)
        values = json.loads(gzip.decompress(base64.b64decode(block)))
        for key, ref in index.items():
            self.assertEqual(values[ref["pos"]], raw["P"][key])

    def test_client_roundtrip(self):
        import struct
        import tempfile
        from pathlib import Path
        from benchvision_dump.hub.itl import client_record, read_itl, stats
        from benchvision_dump.legacy_report import read_summary
        obj = {"uid": 2**62+1, "itls": [[], [-0.0, 5e-324, 0.00001234567890123456]] * 4200}
        h = report_storage.record("客户端原始结果", obj)
        self.assertGreater(h.count('class="itl-part"'), 1)
        restored = client_record(h.encode())
        self.assertEqual(restored, obj)
        self.assertEqual(struct.pack("d", restored["itls"][1][0]), struct.pack("d", -0.0))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "test.html"
            p.write_text('<div class="logo">BenchVision</div>abc</div>' + h +
                         report_storage.record("采集覆盖与开销", {"targets":[]}), encoding="utf-8")
            self.assertEqual(read_itl(p), stats(obj))
            self.assertEqual(read_summary(p)[0]["metrics"], obj)
            p.write_text(h[:-15])
            self.assertEqual(read_itl(p), {})

    def test_series_preserve_values(self):
        from benchvision_dump.compact import series_block
        lines = [[[0, -0.0], [1, None]], [[0, 0.0], [1, None]], [[0, -0.0], [1, None]]]
        data = json.loads(gzip.decompress(base64.b64decode(series_block(lines))))
        self.assertEqual(len(data['axes']), 1)
        self.assertEqual(len(data['values']), 2)
        expanded = [list(zip(data['axes'][t], data['values'][v])) for t,v in data['refs']]
        self.assertEqual(json.dumps(expanded), json.dumps(lines))

    def test_multiple_targets_without_commands(self):
        from benchvision_dump.report_data import normalize
        from benchvision_dump.pd_report import replay, command_details
        targets = [dict(role=r[0], target_id=r, url='http://'+r) for r in ('P0','P1','P2','D')]
        m, *_ = normalize(dict(run_id='capture-test', config={}, metrics_timeseries=dict(targets=targets),
                               metrics=dict(completed=1, duration=1)), [])
        self.assertIn('http://P2', replay(m))
        self.assertEqual(command_details(m)[0].count('未记录服务启动命令'), 4)
