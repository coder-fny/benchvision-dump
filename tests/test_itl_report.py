import unittest
from benchvision_dump import itl_report, pd_report


class ITLReportTest(unittest.TestCase):
    def test_stream_intervals(self):
        metrics = dict(itls=[[.01, .02], [], [.03, None, True, -1, float('nan'), .04]])
        stats, bins, step = itl_report.summarize(metrics)
        self.assertEqual(sum(bins), 4)
        for actual, expected in zip(stats, (25,10,25,37,38.5,39.7,40)):
            self.assertAlmostEqual(actual,expected)
        self.assertIn('25.000', pd_report.latency_cards([], metrics))
        self.assertIn('P99', itl_report.panel(stats,bins,step))

    def test_summary_only(self):
        stats,bins,step=itl_report.summarize(dict(mean_itl_s=.05,median_itl_ms=33))
        self.assertEqual(stats,[50,None,33,None,None,None,None])
        self.assertIn('仅有客户端汇总值',itl_report.panel(stats,bins,step))

    def test_missing(self):
        self.assertEqual(itl_report.summarize(dict(itls=[[]],mean_itl_ms=0))[0],[None]*7)
        self.assertEqual(itl_report.summarize(dict(itls=[0,.001],p90_itl_ms=3))[0][3],3)
