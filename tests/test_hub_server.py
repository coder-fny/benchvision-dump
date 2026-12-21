"""Exercise Hub using only a temporary catalog and synthetic summaries."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from benchvision_dump.hub import server


class HubCatalog(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        home = patch.object(server.config, 'home_dir', return_value=self.root)
        home.start()
        self.addCleanup(home.stop)
        server.initialize(None, 8719)
        self.addCleanup(lambda: server.db.close())

    def test_empty_import_and_reopen(self):
        server.scan()
        self.assertEqual(server.listing()['rows'], [])
        body = b'<title>BenchVision</title><meta name="benchvision-itl-ms" content="10,9,15,18,20">'
        uid = server.upload(io.BytesIO(body), len(body), 'first.html')['id']
        self.assertTrue(server.upload(io.BytesIO(body), len(body), 'copy.html')['duplicate'])
        with server.db:
            cid = server.categorize(dict(action='create', name='baseline', ids=[uid]))
        server.db.close()
        server.initialize(None, 8719)
        server.scan()
        row, = server.listing()['rows']
        self.assertTrue(row['archived'])
        self.assertEqual(row['category'], cid)
        self.assertEqual(float(row['itl90']), 15)
        with server.db:
            server.categorize(dict(action='remove', category=cid))
        self.assertNotIn('category', server.listing()['rows'][0])
        self.assertTrue(Path(row['local_path']).is_file())

    def test_sync_and_disable(self):
        reports = self.root/'reports'
        reports.mkdir(exist_ok=True)
        f = reports/'report.html'
        f.write_text('<title>BenchVision</title><h1>单 P · sample</h1>', encoding='utf-8')
        server.scan()
        self.assertEqual(server.listing()['rows'][0]['group'], '单P')
        with server.db:
            server.configure([])
        server.scan()
        self.assertEqual(server.listing()['rows'], [])
        self.assertTrue(f.is_file())
