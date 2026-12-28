"""Synthetic app-server and CLI receipts. No login or external API."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from automation import workbench_desktop as desktop, workbench_native as native, workbench_worker as worker
from automation.workbench_execution import Demo, TaskError
from automation.workbench_usage import Usage
from tests.test_workbench_desktop import response, completed, item
from tests.test_workbench_native import child, stream, thread_id
from tests.test_workbench_stream import task
from tests.test_workbench_worker import parts


def update(total, **ids):
    return {"method": "thread/tokenUsage/updated", "params": {
        "threadId": "thread", "turnId": "turn", **ids,
        "tokenUsage": {"total": {"totalTokens": total, "cachedInputTokens": 4, "reasoningOutputTokens": 2},
                       "last": {"totalTokens": 6}}}}


class WorkbenchUsage(unittest.TestCase):
    def setUp(self):
        self.usage = Usage()
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()

    def invoke(self, *events, warm=False):
        account = {"type": "chatgpt"}
        auth = response(2, account=account)
        ready = response(3, thread=dict(id="thread", ephemeral=True, path=None, turns=[], environments=[]),
                         approvalPolicy="never", sandbox={"type": "readOnly"}, isolatedDynamicTools=True,
                         model="fake", modelProvider="openai", reasoningEffort="high", instructionSources=[])
        data = {"messages": [{"role": "user", "content": "test"}], "images": []}
        start = [response(1), auth, ready]
        slot = tools = None
        if warm:
            start.append(response(6, account=account))
            tools = SimpleNamespace(specs=[])
            bound = SimpleNamespace(usage=self.usage, result=lambda text: {"content": text, "files": []})
            slot = SimpleNamespace(bind=lambda *args: (data, bound, None))
        return desktop.conversation(child(start + list(events)), self.root, "fake", "high", "test",
                                    None if warm else data, lambda: False, tools, warm=slot,
                                    usage=None if warm else self.usage)

    def test_main_and_warm_use_each_threads_last_total_once(self):
        for warm in (False, True):
            self.invoke(update(21), response(4, turn={"id": "turn"}), update(43), update(43),
                        update(9000, threadId="foreign"), update(9000, turnId="stale"),
                        item("agentMessage", phase="final_answer", text="ok"), completed(), warm=warm)
        self.assertEqual(self.usage.snapshot(), dict(tokens=86, complete=True, images=0))

    def test_partial_failure_retains_only_verified_counts(self):
        with self.assertRaises(ValueError):
            self.invoke(response(4, turn={"id": "turn"}), update(17), completed("failed"))
        with self.assertRaises(ValueError):
            self.invoke(response(4, turn={"id": "turn"}), update(999, turnId="foreign"), completed("failed"))
        self.assertEqual(self.usage.snapshot(), dict(tokens=17, complete=False, images=0))

    def test_parallel_calls_and_second_turn_in_one_thread(self):
        primary = self.usage.begin()
        self.usage.record(primary, 30)
        self.usage.begin(primary)
        self.assertFalse(self.usage.snapshot()["complete"])
        self.usage.record(primary, 52)

        def review(index):
            meter = self.usage.begin()
            self.usage.record(meter, index)
            self.usage.record(meter, index + 1)

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(review, range(40)))
        self.assertEqual(self.usage.snapshot(), dict(tokens=52 + sum(range(1, 41)), complete=True, images=0))
        self.assertEqual(Usage().snapshot(), dict(tokens=0, complete=True, images=0))

    def test_search_and_image_usage_count_cached_input_and_reasoning_only_once(self):
        for kind, receipt in (("search", {"total_tokens": 31, "input_tokens": 20, "output_tokens": 11}),
                              ("image", {"input_tokens": 19, "output_tokens": 8, "cached_input_tokens": 12,
                                         "reasoning_output_tokens": 5})):
            events = stream(thread_id(), kind)
            events[-1]["usage"] = receipt
            native._response(child(events), "query", kind, native._Generated(self.root), self.usage)
        self.assertEqual(self.usage.snapshot(), dict(tokens=58, complete=True, images=1))
        native._response(child(stream(thread_id(), "image")), "test", "image", native._Generated(self.root), self.usage)
        self.assertEqual(self.usage.snapshot(), dict(tokens=58, complete=False, images=2))

    def test_malformed_or_absent_usage_never_becomes_a_made_up_charge(self):
        for raw in (None, True, "123", -1, 3.5, 2 ** 53, [], {}):
            usage = Usage()
            usage.native(usage.begin(), {"input_tokens": 20, "output_tokens": raw})
            usage.record(usage.begin(), raw)
            self.assertEqual(usage.snapshot(), dict(tokens=0, complete=False, images=0))

    def test_model_rates_apply_only_to_new_tokens_even_on_resumed_children(self):
        meter = Usage("sol", {"sol": 100, "astra": 400, "luna": 5})
        parent, child = meter.begin(), meter.begin()
        meter.budget(615, 12)
        meter.record(parent, 2)
        meter.record(child, 1, "astra")
        meter.record(child, 1, "astra")
        meter.begin(child)
        meter.record(child, 3, "luna")
        self.assertFalse(meter.exhausted())
        meter.record(child, 4, "luna")
        meter.budget(1000, 11)
        self.assertTrue(meter.exhausted())
        self.assertEqual(meter.snapshot(), dict(tokens=6, images=0, complete=True,
                                               other_models={"astra": 1, "luna": 3}))
        with self.assertRaises(ValueError):
            meter.record(child, 5, "unknown")
        self.assertFalse(meter.snapshot()["complete"])

    def test_silent_receipt_triggers_progress_and_updates_point_budget(self):
        lease = worker.Lease(dict(task(), model="luna", point_rates={"luna": 5}), threading.Event())
        site = Mock()
        site.post.return_value = {"ok": True, "point_budget": 15}
        exhausted = threading.Event()
        budget = lease.usage.budget
        def received(*args):
            budget(*args)
            exhausted.set()
        lease.usage.budget = received
        progress = worker.Progress(site, lease)
        self.addCleanup(progress.close)
        lease.usage.record(lease.usage.begin(), 3)
        self.assertTrue(exhausted.wait(3))
        self.assertTrue(lease.usage.exhausted())
        self.assertEqual(site.post.call_args.args[1]["usage"]["tokens"], 3)

    def test_ultra_budget_in_hundredths_of_a_point(self):
        lease = worker.Lease(dict(task(), model="sol", point_rates={"sol": 100}), threading.Event())
        site = Mock()
        for budget in (100_000_000_001, 200_000_000_000):
            site.post.return_value = {"ok": True, "point_budget": budget}
            lease.renew(site)
            self.assertFalse(lease.usage.exhausted())
        site.post.return_value = {"ok": True, "point_budget": 200_000_000_001}
        with self.assertRaises(worker.Unavailable):
            lease.renew(site)

    def test_lease_renewal_carries_cumulative_usage_without_extra_polls(self):
        lease = worker.Lease(task(), threading.Event())
        site = Mock()
        lease.renew(site)
        site.post.assert_called_once_with("renew", lease.ticket)
        meter = lease.usage.begin()
        for total in (13, 24, 24):
            lease.usage.record(meter, total)
            lease.renew(site)
            site.post.assert_called_with("renew", {**lease.ticket,
                                                    "usage": dict(tokens=total, complete=True, images=0)})
        self.assertEqual(site.post.call_count, 4)
        self.assertNotIn("usage", lease.ticket)

    def test_budget_checked_before_spending_again(self):
        lease = worker.Lease(task(), threading.Event())
        site = Mock()
        site.post.return_value = {"ok": True, "token_budget": 25}
        lease.renew(site)
        self.usage = lease.usage
        self.assertFalse(self.usage.exhausted())
        self.assertEqual(self.invoke(response(4, turn={"id": "turn"}), update(25),
                                     {"method": "item/tool/call", "id": 22, "params": {}}, warm=True),
                         {"quota_reached": True})
        self.assertTrue(self.usage.exhausted())
        self.assertEqual(self.invoke(), {"quota_reached": True})
        self.assertEqual(self.usage.snapshot()["tokens"], 25)

    def test_main_native_and_parallel_reviews_share_only_their_job_meter(self):
        with patch.object(desktop, "installed_cli", return_value=Path(__file__)):
            app = desktop.Desktop()
        app.catalog = Demo.catalog

        def invoke(cwd, model, effort, payload, cancelled, tools=None, progress=None, usage=None):
            if tools is None:
                usage.record(usage.begin(), 20)
            else:
                tools.usage.record(tools.usage.begin(), 50)
                tools.consult(["one", "two"])
                tools.native("image", "query", [])
            return {"reply": {"content": "ok", "files": []}}

        def image(*args, usage):
            usage.image()
            usage.native(usage.begin(), {"input_tokens": 8, "output_tokens": 3})

        with patch.object(app, "invoke", side_effect=invoke), patch.object(native, "available", return_value=True), \
                patch.object(native, "run", side_effect=image):
            app.execute(self.root, task()["messages"], lambda: False, usage=self.usage)
        self.assertEqual(self.usage.snapshot(), dict(tokens=101, complete=True, images=1))

    def test_result_reports_usage_on_success_failure_and_offline(self):
        for failure in (None, TaskError("test"), worker.ExecutorOffline()):
            job, site = task(), Mock(demo=False, desktop=False)
            lease = worker.Lease(job, threading.Event())

            def execute(*args, usage, **kwargs):
                usage.record(usage.begin(), 77)
                if failure:
                    raise failure
                return {"content": "ok", "files": [], "usage": {"tokens": 9999}}

            app = SimpleNamespace(demo=False, catalog=Demo.catalog, uses_usage=True, execute=execute)
            try:
                worker.process(site, app, self.root, job, lease)
            except worker.ExecutorOffline:
                self.assertIsInstance(failure, worker.ExecutorOffline)
            action, data, headers = site.request.call_args.args
            self.assertEqual(action, "result")
            receipt = parts((headers["Content-Type"], data))
            self.assertEqual(receipt["status"], b"failed" if failure else b"completed")
            self.assertEqual(json.loads(receipt["usage"]), dict(tokens=77, complete=True, images=0))
            self.assertNotIn("usage", lease.ticket)
