import unittest
from benchvision_dump.hub.itl import stats,read_itl
import tempfile
from pathlib import Path


class ITL(unittest.TestCase):
    def test_stream(self):
        values=stats({'itls':[[0.01,0.02],[],[None,0.03,0.04]],'median_itl_ms':24})
        self.assertEqual([float(values[k]) for k in ['itl','itl50','itl90','itl95','itl99']],[25,24,37,38.5,39.7])
        self.assertEqual(stats({'itls':[[],[]],'mean_itl_ms':0}),{})
    def test_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'demo.html'
            path.write_text('<meta name="benchvision-itl-ms" content="10,,20,30,40">')
            self.assertEqual(read_itl(path),{'itl':'10.0','itl90':'20.0','itl95':'30.0','itl99':'40.0'})
