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

    def test_preview_run_id(self):
        head = b'<div class="over">2026.01.01 / SINGLE RUN / PD-abcdef123456</div><h1>PD</h1>'
        preview = server.preview_header(head)
        self.assertIn(b'PD-abcdef123456<button', preview)
        self.assertEqual(server.preview_header(preview), preview)
        self.assertEqual(server.preview_header(b'<h1>Other</h1>'), b'<h1>Other</h1>')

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


class HubStartup(unittest.TestCase):
    def test_second_invocation_reuses_hub_without_scanning(self):
        from threading import Thread
        from contextlib import redirect_stdout
        with server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler) as httpd:
            port = httpd.server_port
            with patch.object(server, 'HOST', f'127.0.0.1:{port}', create=True), \
                    patch.object(server, 'initialize') as initialize, \
                    patch.object(server, 'scan') as scan, redirect_stdout(io.StringIO()) as out:
                thread = Thread(target=httpd.serve_forever, daemon=True)
                thread.start()
                try:
                    self.assertEqual(server.serve(port), 0)
                    self.assertIn(f'http://127.0.0.1:{port}/', out.getvalue())
                    self.assertEqual(server.serve(port, '/unused'), 0)
                    self.assertIn('--data-dir', out.getvalue())
                    initialize.assert_not_called()
                    scan.assert_not_called()
                finally:
                    httpd.shutdown()
                    thread.join()

    def test_other_http_service(self):
        from threading import Thread
        from contextlib import redirect_stderr

        class Other(server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header('Content-Type', 'text/html')
                self.end_headers()
                self.wfile.write(b'<title>Another app</title>')

        with server.ThreadingHTTPServer(('127.0.0.1', 0), Other) as httpd:
            thread = Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            try:
                with redirect_stderr(io.StringIO()) as err:
                    self.assertEqual(server.serve(httpd.server_port), 1)
                self.assertIn('--port 0', err.getvalue())
                self.assertNotIn('http://', err.getvalue())
            finally:
                httpd.shutdown()
                thread.join()
