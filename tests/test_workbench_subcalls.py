"""One desktop, synthetic chat tools and scripted subcalls. No CLI or network."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from automation import workbench_desktop as desktop, workbench_native, workbench_sandbox
from automation.workbench_execution import Cancelled, Demo, ExecutorOffline, TaskError


class DesktopSubcalls(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(desktop, "installed_cli", return_value=Path(__file__)))
        self.enterContext(patch.object(workbench_native, "available", return_value=True))
        self.enterContext(patch.object(workbench_sandbox, "available", return_value=False))
        self.native = self.enterContext(patch.object(workbench_native, "run"))
        self.app = desktop.Desktop()
        self.app.catalog = Demo.catalog

    def tools(self, name, cancelled=lambda: False, model="gpt-6.3-astra", effort="ultra"):
        root = self.root / name
        root.mkdir()
        messages = [{"role": "user", "content": name, "files": []}]

        def capture(cwd, model, effort, payload, cancelled, tools, progress):
            return {"reply": tools}

        with patch.object(self.app, "invoke", side_effect=capture):
            return self.app.execute(root, messages, cancelled, model=model, effort=effort)

    def test_reviews_images_and_search_share_four_slots_and_waits_are_cancellable(self):
        full = threading.Barrier(5, timeout=4)
        release = threading.Event()
        stop = threading.Event()
        waiting = [threading.Event(), threading.Event()]

        def check(index):
            waiting[index].set()
            return stop.is_set()

        first = self.tools("first")
        second = self.tools("second", model="gpt-6-luna", effort="medium")
        third = self.tools("third", lambda: check(0))
        fourth = self.tools("fourth", lambda: check(1))

        def review(cwd, model, effort, request, cancelled):
            self.assertEqual((model, effort), ("gpt-6.3-astra", "ultra"))
            full.wait()
            self.assertTrue(release.wait(5))
            return {"reply": {"content": request["messages"][0]["content"]}}

        def image(root, model, effort, kind, prompt, images, cancelled):
            self.assertEqual((root, model, effort, kind), (second.root, "gpt-6-luna", "medium", "image"))
            full.wait()
            self.assertTrue(release.wait(5))
            return {"text": prompt}

        self.native.side_effect = image
        with patch.object(self.app, "invoke", side_effect=review) as invoke, ThreadPoolExecutor(4) as pool:
            reviews = pool.submit(first.consult, ["a", "b", "c"])
            picture = pool.submit(second.native, "image", "sample", [])
            try:
                full.wait()
                pending = [pool.submit(third.consult, ["late"]), pool.submit(fourth.native, "search", "late", [])]
                for event in waiting:
                    self.assertTrue(event.wait(2))
                stop.set()
                for future in pending:
                    with self.assertRaises(Cancelled):
                        future.result(timeout=2)
            finally:
                stop.set()
                release.set()
            self.assertEqual(reviews.result(), ["a", "b", "c"])
            self.assertEqual(picture.result(), {"text": "sample"})
            self.assertEqual((invoke.call_count, self.native.call_count), (3, 1))

    def test_failures_and_revocation_return_slots_for_four_fresh_reviews(self):
        tools = self.tools("one")
        revoked = self.tools("revoked", lambda: True)
        self.native.side_effect = TaskError("synthetic")
        with self.assertRaises(TaskError):
            tools.native("search", "sample", [])
        with self.assertRaises(Cancelled):
            revoked.native("image", "sample", [])
        self.native.assert_called_once()
        with patch.object(self.app, "invoke", side_effect=ExecutorOffline), self.assertRaises(ExecutorOffline):
            tools.consult(["offline"])

        together = threading.Barrier(4, timeout=3)

        def review(cwd, model, effort, request, cancelled):
            together.wait()
            return {"reply": {"content": "done"}}

        with patch.object(self.app, "invoke", side_effect=review):
            self.assertEqual(tools.consult(["a", "b", "c", "d"]), ["done"] * 4)
