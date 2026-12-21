import shutil
import subprocess
import unittest

from benchvision_dump import kv_wait, pd_report


@unittest.skipUnless(shutil.which("node"), "Node required for offline chart tests")
class QueueTest(unittest.TestCase):
    def check_js(self, js):
        subprocess.run(["node", "-"], input=kv_wait.JS + js, text=True, check=True)

    def test_index(self):
        self.assertIn(kv_wait.JS, pd_report.JS)
        self.check_js("""
        const assert=require('assert').strict
        const source={
          'D0 / vllm:num_requests_waiting{engine="10"}':[[1,2]],
          'D0 / vllm:num_requests_kv_fetch_by_stage{stage="in_progress",engine="2"}':{block:2,pos:3},
          'D0 / vllm:num_requests_waiting_by_reason{engine="2",reason="capacity"}':[[1,1]],
          'D0 / vllm:num_requests_running{engine="1"}':[[1,2]]
        }
        const {entries,ranks}=waitIndex(source)
        assert.deepEqual(ranks,['D0 / DP 1','D0 / DP 2','D0 / DP 10'])
        assert.deepEqual(entries.map(e=>e.field),['waiting','in_progress','capacity'])
        assert.deepEqual(entries[1].ref,{block:2,pos:3})
        assert.equal(waitIndex({}).entries.length,0)
        """)

    def test_missing_samples_and_nodes(self):
        self.check_js("""
        const assert=require('assert').strict
        const a={rank:'a',node:'D0',field:'waiting',values:[[1,3],[2,0],[3,1]]}
        const b={rank:'b',node:'D0',field:'waiting',values:[[1,2],[3,0]]}
        const c={rank:'c',node:'D1',field:'waiting',values:[[1.1,1],[2.1,3],[3.1,0]]}
        function totals(entries,ranks){
          return waitRows(entries,ranks,1).map(([,v])=>v.waiting)
        }
        assert.deepEqual(totals([a,b,c],['a','b','c']),[6,null,1])
        assert.deepEqual(totals([a],['a']),[3,0,1])
        assert.deepEqual(totals([a,a],['a']),[null,null,null])
        assert.deepEqual(totals([a],['a','b']),[null,null,null])
        """)
