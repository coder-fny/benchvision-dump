import unittest
from benchvision_dump.hub.performance import client_stats, merge_stats


class Performance(unittest.TestCase):
    def test_windows(self):
        stats={}
        rows=[dict(end=t,prompt=10,output=2,ttft_s=t/10,tpot_ms=4,e2e_s=t) for t in [0.1,0.8,2.5]]
        client_stats(rows,2.5,stats)
        self.assertEqual([float(stats[k]) for k in ('q','q50','q90','it50','ot90','tt50','tt90','tpAvg','e2e90')],[1.2,2,2,20,4,80,216,4,2160])

    def test_partial(self):
        stats={'tt':'500'}
        client_stats([dict(end=1,ttft_s=.1),dict(ttft_s=.2)],3,stats)
        self.assertNotIn('q50',stats)
        self.assertEqual(stats['tt'],'500')
        meta={'ol':'1'}
        merge_stats(meta,{'tp':'0','tpAvg':'0'})
        self.assertEqual(meta['tp'],'-')
