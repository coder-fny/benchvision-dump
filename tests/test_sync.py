import os
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

from benchvision_dump import config, sync


class PlatformDeliveryTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, BMV_HOME=temp.name)
        env.start()
        self.addCleanup(env.stop)

    def archive(self, rid, captured=None):
        config.atomic_write_json(config.runs_dir() / (rid + ".json"), {"id": rid, "type": "bench_run",
                                 "source": "auto", "captured_at": captured or datetime.now().astimezone().isoformat()})

    @patch("shutil.which", return_value="/bin/vibe")
    @patch.object(sync, "identity", return_value="user")
    def test_baseline_retry_and_relogin(self, identity, worker):
        self.archive("old")
        sync.login(None)
        self.archive("new")
        sync.login(None)
        with closing(sync.connect()) as db:
            sync.discover(db)
            self.assertEqual(dict(db.execute("SELECT id,state FROM runs")), {"old": "history", "new": "pending"})
            self.archive("copied-history", "2020-01-01T00:00:00+00:00")
            sync.discover(db)
            with patch.object(sync, "request") as post:
                sync.deliver(db, "user", "copied-history")
                post.assert_not_called()
            self.assertEqual(db.execute("SELECT state FROM runs WHERE id='copied-history'").fetchone(), ("history",))
            with patch.object(sync, "request", side_effect=RuntimeError("offline")):
                sync.deliver(db, "user", "new")
            self.assertEqual(db.execute("SELECT attempts,state FROM runs WHERE id='new'").fetchone(), (1, "pending"))
            with patch.object(sync, "request", return_value={"duplicates": 1}):
                sync.deliver(db, "user", "new")
            self.assertEqual(db.execute("SELECT state,error FROM runs WHERE id='new'").fetchone(), ("sent", None))
        identity.return_value = "other-user"
        with self.assertRaises(RuntimeError):
            sync.login(None)

    @patch("shutil.which", return_value="/bin/vibe")
    @patch.object(sync, "identity", return_value="user")
    def test_only_explicit_upload_sends_new_records(self, identity, which):
        self.archive("history")
        with patch.object(sync, "request") as request, patch("subprocess.Popen") as spawn:
            sync.login(None)
            self.archive("fresh")
            sync.status()
            spawn.assert_not_called()
            request.assert_not_called()
            request.side_effect = RuntimeError("offline")
            self.assertEqual(sync.upload_pending(), 1)
            request.side_effect = None
            request.return_value = {"accepted": 1}
            self.assertEqual(sync.upload_pending(), 0)
            self.assertEqual(request.call_args.args[2]["runs"][0]["id"], "fresh")
            request.reset_mock()
            self.assertEqual(sync.upload_pending(), 0)
            request.assert_not_called()

    def test_export_preserves_id_and_refuses_overwrite(self):
        self.archive("a")
        out = config.home_dir() / "runs.zip"
        args = SimpleNamespace(run_id=["a"], output=str(out))
        sync.export_runs(args)
        with self.assertRaises(FileExistsError):
            sync.export_runs(args)
        with patch.object(sync, "identity", return_value="user"), patch.object(sync, "request", return_value={"accepted": 1}) as post:
            sync.import_bundle(SimpleNamespace(bundle=out))
            self.assertEqual(post.call_args.args[2]["runs"][0]["id"], "a")
