import shutil
import subprocess
import unittest

from benchvision_dump.pd_report import JS, cache_card


class Overview(unittest.TestCase):
    def test_weighted_roles(self):
        groups = {"P": ["a", "b"], "D": ["c"]}
        summary = dict(a=dict(delta=dict(local_hits=1, local_queries=1, external_hits=0, external_queries=0)),
                       b=dict(delta=dict(local_hits=0, local_queries=9, external_hits=3, external_queries=5)),
                       c=dict(delta=dict(local_hits=9, local_queries=9, drafts=4, accepted_tokens=9)))
        card = cache_card(groups, summary)
        for text in ("10.00%", "60.00%", "3.250"):
            self.assertIn(text, card)
        del summary["b"]
        self.assertEqual(cache_card(groups, summary).count("<b>-</b>"), 2)
        self.assertIn("100.00%", cache_card({"D":["c"]}, summary))

    @unittest.skipUnless(shutil.which("node"), "Node required to test browser calculations")
    def test_cumulative_window(self):
        script = JS[JS.index("function cumulativePoint"):JS.index("function trend()")]
        subprocess.run(["node", "-e", """
const assert=require('assert'), step=1, duration=12, ctx={clientSeconds:6,completed:3}
const points={D:Array.from({length:13},(_,t)=>({t,elapsed:1,qps:[5,6,10].includes(t)?1:0}))}
function markGaps(line){return line}
""" + script + """
assert.equal(benchWindow.start,4)
assert.equal(benchWindow.end,10)
const line=cumulativeServer(points.D,p=>p.qps)
assert.equal(line.length,6)
assert.equal(line.at(-1)[1],.5)
assert.equal(line[3][1],.5)
assert.equal(excludedPhase(11),'收尾阶段')
assert.equal(benchmarkWindow(points,6,3.9,3,12,1).start,3.9)
points.D[8].qps=null
assert.equal(cumulativeServer(points.D,p=>p.qps).length,3)
"""], check=True)
