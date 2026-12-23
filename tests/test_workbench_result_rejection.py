"""Synthetic output rejection. No account, network, standing worker or model."""
import json
import os
import stat
from pathlib import Path
import secrets
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import uuid

from automation import workbench_execution as execution
from automation import workbench_worker as worker
from tests.test_workbench_worker import parts


class ResultRejection(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.job = dict(id=str(uuid.uuid4()), lease=secrets.token_urlsafe(32),
                        messages=[dict(role="user", content="synthetic", files=[])])
        self.site = Mock(desktop=False, demo=True)
        self.site.post.return_value = {"ok": True}
        self.executor = SimpleNamespace(demo=False, uses_usage=True, catalog=execution.Demo.catalog,
                                        execute=Mock(side_effect=self.execute))
        # Test the transport independently of the isolated document reader.
        self.enterContext(patch.object(execution, "helper", return_value={"ok": True}))

    @staticmethod
    def execute(task, messages, cancelled, *, usage, **options):
        usage.record(usage.begin(), 963)
        usage.image()
        usage.begin()  # A missing child receipt must stay incomplete.
        (task / "out" / "result.txt").write_bytes(b"private attachment")
        return {"content": "private reply", "files": ["result.txt"]}

    def process(self):
        self.lease = worker.Lease(self.job, threading.Event())
        worker.process(self.site, self.executor, self.root, self.job, self.lease)

    def results(self):
        return [parts((call.args[2]["Content-Type"], call.args[1]))
                for call in self.site.request.call_args_list if call.args[0] == "result"]

    def check_receipt(self, row):
        self.assertEqual(set(row), {"status", "content", "usage", "id", "lease"})
        self.assertEqual(row["status"], b"failed")
        self.assertEqual(row["content"].decode(), worker.RESULT_REJECTED)
        self.assertEqual((row["id"].decode(), row["lease"].decode()), (self.job["id"], self.job["lease"]))
        self.assertEqual(json.loads(row["usage"]), {"tokens": 963, "images": 1, "complete": False})

    @unittest.skipUnless(os.name == "nt", "Windows long profiles")
    def test_long_office_profile_and_readonly_documents_survive_neither_cleanup_nor_restart(self):
        def profile(job):
            documents = job / ".runtime" / "Documents"
            documents.mkdir(parents=True)
            os.chmod(documents, stat.S_IREAD)
            folder = job / ".runtime" / ("a" * 110) / ("b" * 110)
            folder.mkdir(parents=True)
            self.assertGreater(len(str(folder)), 260)
            (folder / "help.xhp").write_bytes(b"local")

        with tempfile.TemporaryDirectory(prefix="job-", dir=worker._cleanup_path(self.root)) as tmp:
            profile(Path(tmp))
        self.assertFalse(Path(tmp).exists())
        abandoned = self.root / "job-synthetic"
        abandoned.mkdir()
        profile(Path(worker._cleanup_path(abandoned)))
        worker._remove_stale_job(abandoned)
        self.assertFalse(abandoned.exists())

    def test_rejected_final_becomes_one_plain_failure_on_the_same_lease(self):
        for status in (400, 413, 415, 422):
            with self.subTest(status=status):
                self.site.reset_mock()
                self.executor.execute.reset_mock()
                self.site.request.side_effect = [worker.Rejected(status), {"ok": True}]
                self.process()
                original, failure = self.results()
                self.assertEqual(original["status"], b"completed")
                self.assertEqual(original["files"], b"private attachment")
                self.assertEqual(original["usage"], failure["usage"])
                self.check_receipt(failure)
                self.executor.execute.assert_called_once()

    def test_reserve_part_finalize_and_staged_result_rejections(self):
        for phase, status in (("reserve", 400), ("part", 413), ("finish", 415), ("result", 422)):
            with self.subTest(phase=phase), patch.object(worker, "SMALL_BYTES", 16):
                self.site.reset_mock()
                self.executor.execute.reset_mock()
                key = str(uuid.uuid4())
                path = "uploads/" + key
                deleted = []
                rejected = False

                def reply(action, body, headers, method="POST"):
                    nonlocal rejected
                    if method == "DELETE":
                        deleted.append(action)
                        return {"ok": True}
                    step = ("reserve" if action == "uploads" else "part" if method == "PUT"
                            else "finish" if action == path else "result")
                    if not rejected and step == phase:
                        rejected = True
                        raise worker.Rejected(status)
                    if step == "reserve":
                        return {"id": key, "part_size": 16}
                    return {"ok": True}

                self.site.request.side_effect = reply
                self.process()
                self.assertTrue(rejected)
                rows = self.results()
                if phase == "result":
                    self.assertEqual(json.loads(rows.pop(0)["upload_ids"]), [key])
                self.assertEqual(len(rows), 1)
                self.check_receipt(rows[0])
                self.assertEqual(deleted, [path] if phase in ("part", "finish") else [])
                self.executor.execute.assert_called_once()

    def test_auth_lease_and_other_rejections_do_not_send_replacements(self):
        for status in (401, 403, 404, 409, 410, 429):
            for staged in (True, False):
                with self.subTest(status=status, staged=staged), patch.object(worker, "SMALL_BYTES", 16 if staged else 50):
                    self.site.reset_mock()
                    self.site.request.side_effect = worker.Rejected(status)
                    with self.assertRaises(worker.Rejected) as rejected:
                        self.process()
                    self.assertEqual(rejected.exception.status, status)
                    self.site.request.assert_called_once()
                    self.assertEqual(len(self.results()), int(not staged))
        self.site.reset_mock()
        self.site.post.side_effect = worker.Rejected(400)
        with self.assertRaises(worker.Rejected):
            self.process()
        self.site.request.assert_not_called()

    def test_lease_lost_during_rejection_and_rejection_of_failure_never_loop(self):
        def lose_lease(*args):
            self.lease.lost.set()
            raise worker.Rejected(400)
        self.site.request.side_effect = lose_lease
        with self.assertRaises(worker.Rejected):
            self.process()
        self.site.request.assert_called_once()
        self.site.reset_mock()
        self.site.request.side_effect = worker.Rejected(400)
        with self.assertRaises(worker.Rejected):
            self.process()
        self.assertEqual(len(self.results()), 2)
        self.check_receipt(self.results()[1])
        self.site.reset_mock()
        self.executor.execute.side_effect = worker.TaskError("synthetic failure")
        with self.assertRaises(worker.Rejected):
            self.process()
        self.site.request.assert_called_once()
        self.assertEqual(self.results()[0]["content"], b"synthetic failure")

    def test_uncertain_delivery_reuses_identical_completed_bytes_without_reexecution(self):
        self.site.request.side_effect = [worker.Unavailable(), {"ok": True}]
        self.process()
        first, retry = self.site.request.call_args_list
        self.assertEqual(first, retry)
        self.assertEqual(self.results()[1]["status"], b"completed")
        self.executor.execute.assert_called_once()
