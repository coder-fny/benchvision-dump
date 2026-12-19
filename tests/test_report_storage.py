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
