from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchvision_dump.eplb import LogWindow, parse_event


class TestEplb(unittest.TestCase):
    step = 'INFO 12-16 09:00:02 EPLB step: 6 for model m: avg_tokens=24.00, max_tokens=32, balancedness=0.7500, steps until the next rearrangement: 10'
    heat = '[eplb/worker] Expert hotness imbalance, current: mean=1.250 max=1.500, updated: mean=1.100 max=1.200'

    def test_sources(self):
        self.assertEqual(parse_event(self.step)['balancedness'], .75)
        self.assertEqual(parse_event(self.heat)['current_max'], 1.5)
        self.assertEqual(parse_event(self.heat)['update_mean'], 1.1)
        self.assertIsNone(parse_event(self.step.replace('max_tokens=32', 'max_tokens=0')))
        self.assertIsNone(parse_event(self.heat.replace('1.500', 'nan')))

    def test_boundaries(self):
        with TemporaryDirectory() as folder:
            p = Path(folder)/'worker.log'
            p.write_text(self.step+'\n')
            config = dict(targets=[dict(target_id='D0')],
                          eplb_logs=[dict(target_id='D0',path=str(p))])
            w = LogWindow(config)
            with p.open('a') as f:
                f.write('not EPLB\n'+self.heat+'\n')
            w.finish()
            self.assertEqual(len(w.events), 1)
            self.assertEqual(w.events[0]['current_mean'], 1.25)
            w = LogWindow(config)
            p.write_text('')
            w.finish()
            self.assertTrue(w.warnings)
            self.assertFalse(w.events)
