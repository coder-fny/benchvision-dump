"""Check shared timeline evidence at every sample, including incomplete windows."""
import json
import unittest

from benchvision_dump.report.charts import completions
from benchvision_dump.report.generator import timeline_block


class TestTimeline(unittest.TestCase):
    def test_engine_rates_and_aggregate_agree(self):
        frames = []
        for i in range(35):
            frame = dict(t=i/60, fetch_windows={}, D={})
            for k, dt in (("d0", 1000), ("d1", 1010)):
                frame["fetch_windows"][k] = dict(monotonic_mid_ms=i*dt)
                frame["D"][k] = dict(counter_rates_allowed=i > 0, request_success_total=i*2,
                                     request_counter_schema="stable", source_target=k)
            frames.append(frame)
        frames[13]["D"]["d1"]["counter_rates_allowed"] = False
        rates = {}
        html = completions(frames, ["D"], rates)
        chart = json.loads(html.split("data-viz-chart>")[1].split("</script>")[0])
        for i, (_, actual) in enumerate(chart["views"]["qps"]["rows"]):
            a, b = rates["D"]["d0"][i], rates["D"]["d1"][i]
            if a is None or b is None:
                self.assertIsNone(actual)
            else:
                self.assertAlmostEqual(a+b, actual)
                self.assertAlmostEqual(actual, 2+2000/1010)
        self.assertEqual(rates["D"]["d0"][15], 2)
        self.assertIsNone(rates["D"]["d1"][15])
        self.assertIsNotNone(rates["D"]["d1"][-1])

    def test_no_verified_interval_no_qps(self):
        frames = [dict(t=i/60, fetch_windows={"s": {}}, D={"s": dict(
            counter_rates_allowed=False, request_success_total=i,
            request_counter_schema="stable", source_target="s")}) for i in range(16)]
        rates = {}
        html = completions(frames, ["D"], rates)
        self.assertFalse(rates)
        self.assertIn("累计完成", html)
        self.assertNotIn("QPS", html)

    def test_only_slot_aligned_experts_and_safe_labels(self):
        series = [dict(source="log", points=[dict(step=12, balancedness=.7)]),
                  dict(source="metrics", target="D0", role="D", labels=[["rank", "</script>"]],
                       points=[dict(slot=4, current_max=1.5, layers={"0": 1.5}), dict(current_max=99)])]
        html = timeline_block(dict(interval_ms=200), dict(series=series), {})
        self.assertEqual(html.count("</script>"), 1)
        data, _ = json.JSONDecoder().raw_decode(html.split("const options = ")[1])
        self.assertEqual(data["interval"], 200)
        self.assertEqual(len(data["experts"]), 1)
        self.assertEqual(data["experts"][0]["points"], [dict(slot=4, current_max=1.5)])
