"""Loopback and synthetic lease tests. No credentials, remote calls or model runs."""
import json
import secrets
import socket
import ssl
import tempfile
import threading
import time
import unittest
import uuid
from collections import Counter, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

from automation import workbench_execution as execution
from automation import workbench_worker as worker
from automation.workbench_activity import Activity, STOPPED


def task(text="题目"):
    return {"id": str(uuid.uuid4()), "lease": secrets.token_urlsafe(32),
            "messages": [{"role": "user", "content": text, "files": []}]}


class Transport(unittest.TestCase):
    def test_eight_slot_worker_negotiates_with_both_older_page_versions(self):
        site = worker.Site("http://127.0.0.1:8080", secrets.token_urlsafe(32), True)
        self.addCleanup(site.close)
        site.max_parallel = worker.MAX_PARALLEL
        for reply, expected in [({}, 2), ({"parallel": 4}, 4), ({"parallel": 8}, 8),
                                ({"parallel": 4}, 4), ({"parallel": 9}, 1), ({"parallel": "8"}, 1)]:
            with patch.object(site, "post", return_value={"ok": True, **reply}) as post:
                site.heartbeat(True, execution.Demo.catalog)
                payload = post.call_args.args[1]
                self.assertEqual((payload["parallel"], payload["max_parallel"]), (4, 8))
                self.assertEqual(site.parallel, expected)

    def test_only_explicit_confirmation_enables_four_slots_and_rollback_restores_two(self):
        site = worker.Site("http://127.0.0.1:8080", secrets.token_urlsafe(32), True)
        self.addCleanup(site.close)
        site.max_parallel = 4
        for response, expected in [({}, 2), ({"parallel": 4}, 4), ({}, 2),
                                   ({"parallel": 2}, 2), ({"parallel": 99}, 1), ({"parallel": "4"}, 1)]:
            with patch.object(site, "post", return_value={"ok": True, **response}) as post:
                site.heartbeat(True, execution.Demo.catalog)
                self.assertEqual(post.call_args.args[1]["parallel"], 4)
                self.assertEqual(site.parallel, expected)
        site.max_parallel = 1
        with patch.object(site, "post", return_value={"ok": True, "parallel": 4}):
            site.heartbeat(True, execution.Demo.catalog)
        self.assertEqual(site.parallel, 1)

    def test_keepalive_and_never_replay_after_server_consumes_claim(self):
        seen = []
        key = secrets.token_urlsafe(32)

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((self.client_address, self.path, body, self.headers["X-Workbench-Key"] == key))
                if len(seen) == 2:
                    self.close_connection = True
                    return
                data = b'{"ok":true}'
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
            thread.start()
            site = worker.Site(f"http://127.0.0.1:{server.server_port}", key, True)
            try:
                site.heartbeat(False)
                with self.assertRaises(worker.Unavailable):
                    site.post("claim", {"parallel": 2})
                site.heartbeat(False)
                self.assertEqual(len(seen), 3)
                self.assertEqual(seen[0][0], seen[1][0])
                self.assertNotEqual(seen[1][0], seen[2][0])
                self.assertEqual(seen[1][1:3], (worker.BASE + "claim", {"parallel": 2}))
                self.assertTrue(all(row[-1] for row in seen))
            finally:
                site.close()
                server.shutdown()
                thread.join()

    def test_dns_is_cached_and_a_stalled_family_does_not_block_verified_peer(self):
        origin = worker._SecureOrigin("test.invalid", None)
        self.assertTrue(origin.context.check_hostname)
        self.assertEqual(origin.context.verify_mode, ssl.CERT_REQUIRED)
        first, second = ("::1", 443, 0, 0), ("127.0.0.1", 443)
        rows = [(socket.AF_INET6, 1, 6, "", first), (socket.AF_INET, 1, 6, "", second)]
        stalled, released, closed = threading.Event(), threading.Event(), threading.Event()
        early = Mock()
        early.close.side_effect = closed.set
        attempts = []

        def dial(address, deadline):
            attempts.append(address[1])
            if address[1] == first:
                stalled.set()
                released.wait(3)
                return early
            return Mock()

        with patch.object(socket, "getaddrinfo", return_value=rows) as resolve, \
                patch.object(origin, "_dial", side_effect=dial), patch.object(worker, "ADDRESS_DELAY", .01):
            try:
                origin.connect(1)
                self.assertTrue(stalled.is_set())
                origin.connect(1)
                self.assertEqual(attempts, [first, second, second])
                self.assertEqual(resolve.call_count, 1)
            finally:
                released.set()
            self.assertTrue(closed.wait(1))

    def test_connection_budget_includes_dns_and_failed_addresses(self):
        origin = worker._SecureOrigin("example.invalid", 443)
        stall = threading.Event()
        with patch.object(socket, "getaddrinfo", side_effect=lambda *a, **kw: stall.wait(2) and []) as lookup:
            try:
                start = time.monotonic()
                for _ in range(2):
                    with self.assertRaises(worker.Unavailable):
                        origin.connect(.05)
                self.assertLess(time.monotonic() - start, 1)
                self.assertEqual(lookup.call_count, 1)
            finally:
                stall.set()

    def test_ambiguous_upload_reservation_is_never_retried(self):
        site = Mock()
        site.request.side_effect = worker.Unavailable
        lease = worker.Lease(task(), threading.Event())
        with self.assertRaises(worker.Unavailable):
            worker.stage(site, lease, execution.Output(Path("notes.txt"), "text/plain", 1), [])
        self.assertEqual(site.request.call_count, 1)


class ProgressTests(unittest.TestCase):
    def test_first_text_wakes_a_sender_already_waiting_on_an_idle_stage(self):
        from queue import Queue
        sent = Queue()
        with patch.object(worker, "PROGRESS_INTERVAL", 5):
            progress = worker.Progress(Mock(post=lambda action, data: sent.put(data)), worker.Lease(task(), threading.Event()))
            self.addCleanup(progress.close)
            progress("", "正在接收附件")
            self.assertEqual(sent.get(timeout=2)["stage"], "正在接收附件")
            progress("", "正在阅读附件")
            time.sleep(.05)
            progress("第一个字", "正在回答")
            self.assertEqual(sent.get(timeout=1)["text"], "第一个字")

    def test_buffered_drafts_are_projected_before_transport_including_partial_paths(self):
        from queue import Queue
        sent = Queue()
        progress = worker.Progress(Mock(post=lambda action, data: sent.put(data)), worker.Lease(task(), threading.Event()))
        self.addCleanup(progress.close)
        root = Path(r"C:\Users\Example\Task")
        for suffix in (str(root)[:9], "sandbox:/out/partial"):
            progress(f"https://example.org {root}/out/file.txt {suffix}", "正在回答", draft_root=root)
            self.assertEqual(sent.get(timeout=3)["text"], "https://example.org out/file.txt ")
            progress("", "正在处理")
            self.assertEqual(sent.get(timeout=3)["text"], "")

    def test_many_packets_are_projected_once_per_snapshot_and_redacted_across_boundaries(self):
        from automation.workbench_activity import public_terminal, REDACTED
        view = Activity(None, worker.Lease(task(), threading.Event()))
        view.bind(None, Path.cwd())
        item = dict(id="c", type="commandExecution", command="python test.py")
        view.event("item/started", dict(item=item))
        with patch("automation.workbench_activity.public_terminal", wraps=public_terminal) as project:
            for i in range(1000):
                view.output_delta(dict(itemId="c", delta=f"{i}\r\n"))
            view.output_delta(dict(itemId="c", delta="Authoriz"))
            before = json.loads(view.snapshot())["steps"][0]
            self.assertEqual(before["output"], "\n".join(map(str, range(1000))))
            view.snapshot()
            self.assertEqual(project.call_count, 1)
            view.output_delta(dict(itemId="c", delta="ation: Bearer synthetic\n未结束"))
            self.assertEqual(json.loads(view.snapshot())["steps"][0]["output"], before["output"]+"\n"+REDACTED)
        view.event("item/completed", dict(item=dict(item, exitCode=0)))
        self.assertTrue(json.loads(view.snapshot())["steps"][0]["output"].endswith(REDACTED+"\n未结束"))

    def test_only_confirmed_unchanged_events_are_referenced_and_resync_republishes_everything(self):
        from queue import Queue
        lease = worker.Lease(task(), threading.Event())
        calls, marker = Queue(), str(uuid.uuid4())
        def post(action, body):
            calls.put(body)
            if body["revision"] == 2:
                return {"ok": True, "resync": True}
            if body["revision"] == 4:
                raise worker.Rejected(400)
            return {"ok": True, "snapshot": marker}
        site = Mock(post=post)
        lease.activity = Activity(site, lease)
        lease.activity.event("commentary", dict(id="a", text="进展" * 25000))
        lease.progress = worker.Progress(site, lease)
        self.addCleanup(lease.progress.close)
        lease.progress("初稿", "正在回答")
        first = calls.get(timeout=3)
        for text in ("新稿", "更新"):
            lease.progress(text, "正在回答")
            delta = calls.get(timeout=3)
            self.assertEqual(delta["snapshot"], marker)
            self.assertNotIn("activity", delta)
            retry = calls.get(timeout=3)
            self.assertEqual(retry["activity"], first["activity"])
            self.assertEqual(retry["text"], text)
        lease.activity.frame = "QUJD"
        lease.progress("换图", "正在回答")
        full = calls.get(timeout=3)
        self.assertEqual(full["frame"], "QUJD")
        self.assertIn("activity", full)
        lease.progress("🎉" * 30001, "正在回答")
        self.assertIn("activity", calls.get(timeout=3))

    def test_only_acknowledged_text_is_appended_and_a_mismatch_sends_the_full_revision(self):
        from queue import Queue
        lease = worker.Lease(task(), threading.Event())
        calls = Queue()
        def post(action, body):
            calls.put(body)
            if body["revision"] == 3:
                return {"ok": True, "resync": True}
            return {"ok": True, "base": body["revision"]}
        site = Mock(post=post)
        lease.activity = Activity(site, lease)
        lease.progress = worker.Progress(site, lease)
        self.addCleanup(lease.progress.close)
        draft = "文" * 40000
        lease.progress(draft, "正在回答")
        full = calls.get(timeout=3)
        lease.progress(draft+"🙂", "正在回答")
        delta = calls.get(timeout=3)
        self.assertEqual((delta["text"], delta["base"]), ("🙂", 1))
        self.assertNotIn("activity", delta)
        self.assertLess(len(json.dumps(delta)) * 100, len(json.dumps(full)))
        lease.progress(draft+"🙂新", "正在回答")
        self.assertEqual(calls.get(timeout=3)["base"], 2)
        retry = calls.get(timeout=3)
        self.assertEqual(retry["text"], draft+"🙂新")
        self.assertEqual(retry["activity"], full["activity"])
        lease.progress("更正", "正在回答")
        self.assertNotIn("base", calls.get(timeout=3))

    def test_public_updates_keep_all_multiline_text_and_plan_explanation(self):
        view = Activity(None, worker.Lease(task(), threading.Event()))
        comment = "第一行\n  第二行。 " * 40
        view.event("commentary", dict(id="a", text=comment))
        view.event("turn/plan/updated", dict(explanation="沿用已有的两份资料。", plan=[
            dict(step=comment, status="inProgress")]))
        result = json.loads(view.snapshot())
        self.assertEqual([s["title"] for s in result["steps"]], [comment, "沿用已有的两份资料。"])
        self.assertEqual(result["plan"][0]["title"], comment)
        for i in range(70):
            view.event("commentary", dict(id=str(i), text=comment * 4))
        raw = view.snapshot(final=True)
        steps = json.loads(raw)["steps"]
        self.assertEqual(len(steps), 72)
        self.assertEqual([step["title"] for step in steps[2:]], [comment * 4] * 70)

    def test_quiet_live_tool_retries_latest_snapshot_and_cumulative_usage_without_new_events(self):
        lease = worker.Lease(task(), threading.Event())
        calls, delivered = [], threading.Event()

        def post(action, body):
            calls.append((action, body))
            if len(calls) == 1:
                raise worker.Unavailable
            delivered.set()
            return {"ok": True}

        site = Mock(post=post)
        lease.activity = Activity(site, lease)
        with patch.object(worker, "PROGRESS_INTERVAL", .04):
            lease.progress = worker.Progress(site, lease)
            self.addCleanup(lease.progress.close)
            lease.progress("", "正在处理")
            self.assertFalse(delivered.wait(.1))
            self.assertEqual(calls, [])
            lease.usage.record(lease.usage.begin(), 150)
            self.assertTrue(delivered.wait(2))
            self.assertEqual([name for name, _ in calls], ["live-progress"] * 2)
            first, retry = [body for _, body in calls]
            self.assertEqual(retry, dict(first, revision=2))
            self.assertEqual(retry["usage"]["tokens"], 150)
            lease.progress.close()
            self.assertFalse(lease.cancelled())

    def test_live_steer_ack_wakes_poll_and_a_lost_ack_never_replays_rpc(self):
        lease = worker.Lease(task(), threading.Event())
        view = Activity(Mock(), lease)
        rpc = Mock(active=True, finished=threading.Event(), turn=("thread", "turn"), final_received=False)
        view.bind(rpc, ".")
        command = dict(nonce=str(uuid.uuid4()), kind="steer", message="补充")
        view.dispatch(command)
        self.assertEqual(view.receipts(), [])
        view.received({"id": "live-" + command["nonce"], "result": {}})
        self.assertTrue(view.wake.is_set())
        expected = [{"nonce": command["nonce"], "outcome": "accepted"}]
        attempts = []

        def post(action, payload):
            attempts.append(payload["ack"])
            if len(attempts) == 1:
                raise worker.Unavailable
            view.closed.set()
            return {"command": command}

        view.site.post = post
        view.dispatch(command)
        with patch.object(view.wake, "wait", return_value=True):
            view.poll()
        self.assertEqual(attempts, [expected, expected])
        self.assertEqual(view.receipts(), [])
        rpc.send.assert_called_once()
        sent = rpc.send.call_args.args[0]
        self.assertEqual(sent["method"], "turn/steer")
        self.assertEqual(sent["params"]["clientUserMessageId"], command["nonce"])

    def test_interrupt_error_is_not_a_stop_receipt_until_local_cancellation(self):
        view = Activity(None, worker.Lease(task(), threading.Event()))
        rpc = Mock(active=True, finished=threading.Event(), turn=("thread", "turn"))
        view.bind(rpc, ".")
        stop = dict(nonce=str(uuid.uuid4()), kind="stop")
        view.dispatch(stop)
        self.assertEqual(rpc.send.call_args.args[0]["method"], "turn/interrupt")
        view.received({"id": "live-" + stop["nonce"], "error": {}})
        self.assertEqual(view.receipts(), [])
        with self.assertRaisesRegex(execution.TaskError, STOPPED):
            view.check()
        self.assertEqual(view.receipts(), [{"nonce":stop["nonce"], "outcome":"accepted"}])

    def test_full_snapshots_are_ordered_coalesced_and_preserve_unicode(self):
        job = task()
        lease = worker.Lease(job, threading.Event())
        sent = []
        first, second = threading.Event(), threading.Event()

        def post(action, payload):
            sent.append((action, payload, time.monotonic()))
            (first if len(sent) == 1 else second).set()

        progress = worker.Progress(Mock(post=post), lease)
        self.addCleanup(progress.close)
        progress("private", "reasoning")
        progress("第一段", "正在回答")
        self.assertTrue(first.wait(2))
        for i in range(50):
            progress(str(i), "正在回答")
        progress("末" * 59999 + "😀", "正在核对")
        self.assertTrue(second.wait(2))
        progress.close()
        progress("late", "正在回答")
        self.assertEqual(len(sent), 2)
        self.assertGreaterEqual(sent[1][2] - sent[0][2], .42)
        for revision, (action, payload, _) in enumerate(sent, 1):
            self.assertEqual(action, "progress")
            self.assertEqual(payload, {**lease.ticket, "revision": revision, "stage": ("正在回答", "正在核对")[revision-1],
                                       "text": ("第一段", "末" * 59999 + "😀")[revision-1]})

    def test_progress_failure_does_not_interrupt_a_final_result(self):
        for failure in (worker.Unavailable(), worker.Rejected(409)):
            job = task()
            lease = worker.Lease(job, threading.Event())
            posted = threading.Event()

            def post(action, payload):
                if action == "progress":
                    posted.set()
                    raise failure
                return {"ok": True}

            def execute(*args, progress, **kwargs):
                progress("可见文本", "正在回答")
                posted.wait(1)
                return {"content": "最终答复", "files": []}

            site = Mock(post=post)
            with tempfile.TemporaryDirectory() as tmp:
                worker.process(site, executor(execute), Path(tmp), job, lease)
            self.assertTrue(posted.is_set())
            self.assertFalse(lease.cancelled())
            self.assertIn("最终答复".encode(), site.request.call_args.args[1])

    def test_stalled_progress_never_blocks_delivery(self):
        job = task()
        entered, release, sent = threading.Event(), threading.Event(), threading.Event()

        def post(action, payload):
            if action == "progress":
                entered.set()
                release.wait(5)
            return {"ok": True}

        def execute(*args, progress, **kwargs):
            progress("第一段", "正在回答")
            entered.wait(1)
            progress("第二段", "正在回答")
            return {"content": "完成", "files": []}

        site = Mock(post=post, request=lambda *args: sent.set())
        with tempfile.TemporaryDirectory() as tmp:
            run = threading.Thread(target=worker.process, args=(site, executor(execute), Path(tmp), job,
                                   worker.Lease(job, threading.Event())))
            run.start()
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(sent.wait(1))
            finally:
                release.set()
                run.join(2)


def executor(execute):
    return Mock(demo=False, uses_progress=True, uses_history=False, catalog=execution.Demo.catalog,
                ready=lambda root: True, available=lambda: True, execute=execute)


class Parallel(unittest.TestCase):
    def setUp(self):
        self.stop = threading.Event()
        deadline = threading.Timer(6, self.stop.set)
        deadline.start()
        self.addCleanup(deadline.cancel)
        self.jobs = [task(t) for t in ("甲", "乙", "丙")]
        self.queue = deque(self.jobs[:2])
        self.claims = []
        self.renewals = Counter()
        self.results = {}
        self.site = Mock(post=self.post, request=self.request, parallel=2, host="test.invalid", port=secrets.randbelow(65534)+1)

    def post(self, action, body):
        if action == "claim":
            self.claims.append(body)
            return {"job": self.queue.popleft() if self.queue else None}
        if action == "renew":
            self.renewals[body["id"]] += 1
        return {"ok": True}

    def request(self, action, data, headers):
        if action == "result":
            for job in self.jobs:
                if job["id"].encode() in data:
                    self.results[job["id"]] = data
        return {"ok": True}

    def test_four_chats_overlap_and_a_fifth_waits_for_one_slot_with_independent_results(self):
        self.check_overlap("甲乙丙丁戊")

    def test_eight_chats_overlap_and_a_ninth_waits_for_a_result(self):
        self.check_overlap("甲乙丙丁戊己庚辛壬")

    def check_overlap(self, names):
        limit = len(names) - 1
        self.jobs = [task(name) for name in names]
        self.queue = deque(self.jobs)
        self.site.parallel = limit
        together = threading.Barrier(limit, timeout=3)
        last_started = threading.Event()
        folders = {}
        first_results = []

        def execute(root, messages, cancelled, **kwargs):
            name = messages[-1]["content"]
            folders[name] = root
            path = root / "in" / "同名.txt"
            path.write_text(name, encoding="utf-8")
            if name == names[-1]:
                first_results.extend(self.results)
                last_started.set()
            else:
                together.wait()
                if name != names[-2]:
                    last_started.wait(3)
            return {"content": "回复" + path.read_text(encoding="utf-8"), "files": []}

        def receive(*args):
            result = self.request(*args)
            if len(self.results) == len(names):
                self.stop.set()
            return result

        self.site.request = receive
        self.assertEqual(worker.run(self.site, executor(execute), self.stop), 0)
        self.assertEqual(first_results, [self.jobs[-2]["id"]])
        self.assertEqual(len(set(folders.values())), len(names))
        self.assertTrue(all(c == {"parallel": limit} for c in self.claims))
        for name, job in zip(names, self.jobs):
            self.assertIn(("回复" + name).encode(), self.results[job["id"]])
            self.assertFalse(folders[name].exists())

    def test_two_isolated_jobs_never_three_and_no_sleep_after_completion(self):
        self.queue.append(self.jobs[2])
        arrived = threading.Barrier(2)
        third = threading.Event()
        paths, times = {}, {}

        def execute(root, messages, cancelled, **kwargs):
            name = messages[-1]["content"]
            paths[name] = root
            times[name] = time.monotonic()
            if name != "丙":
                arrived.wait(3)
                time.sleep(.05)
                if name == "甲":
                    third.wait(2)
            else:
                third.set()
            return {"content": "回复" + name, "files": []}

        def receive(*args):
            response = self.request(*args)
            if len(self.results) == 3:
                self.stop.set()
            return response

        self.site.request = receive
        with patch.object(worker, "POLL_ACTIVE", 2):
            worker.run(self.site, executor(execute), self.stop)
        self.assertEqual(len(set(paths.values())), 3)
        self.assertGreater(times["丙"], times["乙"] + .04)
        self.assertLess(times["丙"] - times["乙"], 1.5)
        self.assertTrue(all(c == {"parallel": 2} for c in self.claims))
        for name, job in zip("甲乙丙", self.jobs):
            self.assertIn(("回复" + name).encode(), self.results[job["id"]])
            self.assertFalse(paths[name].exists())

    def test_one_lost_lease_does_not_cancel_other_job_or_its_renewal(self):
        first, second, _ = [job["id"] for job in self.jobs]
        lost = threading.Event()
        second_renewed = threading.Event()

        def post(action, body):
            result = self.post(action, body)
            if action == "renew" and self.renewals[body["id"]] > 1:
                if body["id"] == first:
                    second_renewed.wait(2)
                    raise worker.Rejected(409)
                second_renewed.set()
            return result

        def execute(root, messages, cancelled, **kwargs):
            if messages[-1]["content"] == "甲":
                while not cancelled():
                    time.sleep(.01)
                lost.set()
                raise execution.Cancelled
            lost.wait(3)
            return {"content": "完成", "files": []}

        def receive(*args):
            result = self.request(*args)
            self.stop.set()
            return result

        self.site.post = post
        self.site.request = receive
        with patch.object(worker, "RENEW", .1):
            worker.run(self.site, executor(execute), self.stop)
        self.assertEqual(list(self.results), [second])
        self.assertTrue(second_renewed.is_set())
        self.assertTrue(lost.is_set())

    def test_login_loss_drains_other_teacher_without_claiming_again(self):
        together = threading.Barrier(2)

        def execute(root, messages, cancelled, **kwargs):
            together.wait(2)
            if messages[-1]["content"] == "甲":
                raise execution.ExecutorOffline
            time.sleep(.15)
            return {"content": "继续完成", "files": []}

        self.assertEqual(worker.run(self.site, executor(execute), self.stop), 2)
        self.assertEqual(len(self.claims), 2)
        self.assertIn(worker.INTERRUPTED.encode(), self.results[self.jobs[0]["id"]])
        self.assertIn("继续完成".encode(), self.results[self.jobs[1]["id"]])

    def test_once_requests_one_slot_and_checks_lease_before_execution(self):
        run = Mock(return_value={"content": "完成", "files": []})
        self.assertEqual(worker.run(self.site, executor(run), self.stop, once=True), 0)
        self.assertEqual(self.claims, [{}])
        self.assertEqual(self.renewals[self.jobs[0]["id"]], 1)
        self.assertEqual(len(self.results), 1)
        run.assert_called_once()

    def test_monitor_exception_stops_claims_but_drains_both_inflight_jobs(self):
        both = threading.Barrier(3)
        release = threading.Event()

        def heartbeat(ready, *args):
            if ready and threading.current_thread() is not threading.main_thread():
                both.wait(3)
                release.set()
                raise RuntimeError("synthetic monitor failure")

        def execute(*args, **kwargs):
            both.wait(3)
            release.wait(3)
            time.sleep(.05)
            return {"content": "已完成", "files": []}

        self.site.heartbeat = heartbeat
        with patch.object(worker, "HEARTBEAT", .05):
            self.assertEqual(worker.run(self.site, executor(execute), self.stop), 2)
        self.assertEqual(len(self.claims), 2)
        self.assertEqual(len(self.results), 2)
        self.assertTrue(all("已完成".encode() in body for body in self.results.values()))

    def test_shutdown_cancels_both_leases_before_publication(self):
        both = threading.Barrier(2, action=self.stop.set)
        cancelled_names = []

        def execute(root, messages, cancelled, **kwargs):
            both.wait(2)
            if cancelled():
                cancelled_names.append(messages[-1]["content"])
                raise execution.Cancelled
            return {"content": "未取消", "files": []}

        self.assertEqual(worker.run(self.site, executor(execute), self.stop), 0)
        self.assertCountEqual(cancelled_names, ["甲", "乙"])
        self.assertFalse(self.results)
        self.site.heartbeat.assert_called_with(False)

    def test_temporary_outage_during_renewal_recovers_without_a_second_execution(self):
        recovered = threading.Event()

        def post(action, body):
            result = self.post(action, body)
            if action == "renew":
                count = self.renewals[body["id"]]
                if count == 2:
                    raise worker.Unavailable
                if count >= 3:
                    recovered.set()
            return result

        def execute(*args, **kwargs):
            recovered.wait(2)
            return {"content": "恢复", "files": []}

        run = Mock(side_effect=execute)
        self.site.post = post
        with patch.object(worker, "RENEW", .04):
            self.assertEqual(worker.run(self.site, executor(run), self.stop, once=True), 0)
        self.assertTrue(recovered.is_set())
        self.assertEqual(len(self.results), 1)
        run.assert_called_once()

    def test_only_continuous_local_native_claims_wait_and_avoid_a_second_sleep(self):
        engine = executor(Mock())
        engine.local = engine.uses_native = True
        self.site.max_parallel = 8
        drain = threading.Event()
        self.queue.clear()
        self.assertEqual(worker.consume(self.site, engine, None, self.stop, drain, True), 0)
        self.assertEqual(self.claims.pop(), {"native": True, "parallel": 2})

        def empty(action, body):
            result = self.post(action, body)
            if len(self.claims) == 2:
                self.stop.set()
            return dict(result, waited=True)

        self.site.post = empty
        with patch.object(worker, "POLL_ACTIVE", 10):
            self.assertEqual(worker.consume(self.site, engine, None, self.stop, drain, False), 0)
        self.assertEqual(self.claims, [{"native": True, "parallel": 2, "wait": "active"}] * 2)

    def test_warmup_is_optional_and_stops_after_polling(self):
        events = []
        self.queue.clear()
        engine = executor(Mock())
        engine.uses_warm_pool = True

        def warm(root, stop):
            events.append(("warm", root.exists(), stop.is_set()))
            raise RuntimeError("synthetic cold start")

        def claim(action, body):
            events.append(action)
            self.stop.set()
            return {"job": None}

        engine.start_warm = warm
        engine.close_warm = lambda: events.append(("close", self.stop.is_set()))
        self.site.post = claim
        self.assertEqual(worker.run(self.site, engine, self.stop), 0)
        self.assertEqual(events, [("warm", True, False), "claim", ("close", True)])
        self.assertTrue(self.site.heartbeat.call_args_list[0].args[0])
        self.site.heartbeat.assert_called_with(False)


class Downloads(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.job = task("private teacher question")
        self.item = {"id": str(uuid.uuid4()), "name": "private-filename.pdf", "size": 0,
                     "mime": "application/pdf"}
        self.job["messages"][0]["files"] = [self.item]
        self.lease = worker.Lease(self.job, threading.Event())
        self.requests, self.sent, self.identities = [], [], []
        self.key = secrets.token_urlsafe(32)
        self.behavior = "resume"

    def serve(self, data, cutoffs):
        self.item["size"] = len(data)
        state = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_GET(self):
                header = self.headers.get("Range")
                offset = int(header[6:-1]) if header else 0
                state.identities.append((self.headers.get("X-Workbench-Key"),
                                         self.headers.get("X-Job-Id"), self.headers.get("X-Job-Lease")))
                state.requests.append((header, self.client_address[1]))
                if state.behavior == "legacy":
                    offset = 0
                self.send_response(206 if offset else 200)
                self.send_header("Content-Length", str(len(data) - offset))
                self.send_header("Content-Type", state.item["mime"])
                if offset:
                    start = offset + (state.behavior == "bad-range")
                    self.send_header("Content-Range", f"bytes {start}-{len(data)-1}/{len(data)}")
                    if state.behavior == "bad-range":
                        self.send_header("Connection", "close")
                        self.close_connection = True
                        self.end_headers()
                        return
                self.end_headers()
                end = cutoffs.popleft() if cutoffs else len(data)
                self.wfile.write(data[offset:end])
                if end < len(data):
                    self.close_connection = True

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == worker.BASE + "result":
                    state.sent.append(body)
                self.send_response(200)
                self.send_header("Content-Length", "11")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, args=(.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.site = worker.Site(f"http://127.0.0.1:{server.server_port}", self.key, True)
        self.addCleanup(self.site.close)

    def test_resumed_pdf_reaches_desktop_intact_after_two_broken_transfers(self):
        import logging
        import pymupdf as pdf
        from automation import workbench_desktop as desktop
        from automation import workbench_native

        # Independent synthetic PDF with a deterministic stream, exact byte
        # length and a visible text marker. No live model call or school data.
        size = 11560279
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_text((60, 72), "PDF transfer test")
            xref = doc.get_new_xref()
            doc.update_object(xref, "<<>>")
            length = size - 1024
            for _ in range(3):
                doc.update_stream(xref, (bytes(range(256)) * (length // 256 + 1))[:length], compress=False)
                # A fresh trailer ID can have a different escaped length on
                # each serialization. Keep the transfer fixture byte-exact.
                data = doc.tobytes(no_new_id=True)
                if len(data) == size:
                    break
                length += size - len(data)
        self.assertEqual(len(data), size)
        self.serve(data, deque([1018827, 3519951]))
        engine = desktop.Desktop.__new__(desktop.Desktop)
        engine.cli = Path(__file__)
        engine.catalog = execution.Demo.catalog
        engine.warm = None
        read = []

        def invoke(cwd, model, effort, payload, cancelled, tools, *args, **kwargs):
            self.assertEqual((tools.root / "in/user-1.pdf").read_bytes(), data)
            read.append(payload["messages"][-1]["files"][0]["material"])
            tools.usage.record(tools.usage.begin(), 42)
            return {"reply": {"content": "完整接收", "files": []}}

        engine.invoke = invoke
        log = logging.Logger("offline-test")
        with patch.object(worker, "_LOG", log), patch.object(worker, "DOWNLOAD_BACKOFF", .01), \
                patch.object(workbench_native, "available", return_value=False):
            worker.enable_diagnostics(self.folder)
            try:
                worker.process(self.site, engine, self.folder, self.job, self.lease)
            finally:
                for handler in log.handlers:
                    handler.close()
        self.assertEqual(len(read), 1)
        self.assertIn("PDF transfer test", read[0])
        self.assertEqual([r for r, _ in self.requests], [None, "bytes=1018827-", "bytes=3519951-"])
        self.assertEqual(len({port for _, port in self.requests}), 3)
        self.assertEqual(self.identities, [(self.key, self.job["id"], self.job["lease"])] * 3)
        self.assertIn("完整接收".encode(), self.sent[0])
        diagnostics = (self.folder / "worker-events.log").read_text(encoding="utf8")
        for marker in [self.job["id"], self.job["lease"], self.item["id"], self.item["name"],
                       "private teacher", self.key, "PDF transfer test", "完整接收"]:
            self.assertNotIn(marker, diagnostics)
        for phase in ("download-retry", "download-resumed", "execute", "acknowledged"):
            self.assertIn(phase, diagnostics)

    def test_legacy_200_restarts_and_does_not_append(self):
        import io
        self.behavior = "legacy"
        data = b"ABCDEF" * 30000
        self.serve(data, deque([6203]))
        with patch.object(worker, "DOWNLOAD_BACKOFF", .01):
            sink = io.BytesIO()
            self.site.download(self.lease, self.item, sink)
            self.assertEqual(sink.getvalue(), data)
        self.assertEqual([r for r, _ in self.requests], [None, "bytes=6203-"])

    def test_wrong_content_range_rejected_before_model_and_reported(self):
        self.behavior = "bad-range"
        self.serve(b"x" * 1000, deque([43]))
        run = Mock()
        with patch.object(worker, "DOWNLOAD_BACKOFF", .01):
            worker.process(self.site, executor(run), self.folder, self.job, self.lease)
        self.assertIn(worker.TRANSFER_ERROR.encode(), self.sent[0])
        self.assertEqual([r for r, _ in self.requests], [None, "bytes=43-"])
        run.assert_not_called()

    def test_repeated_stalls_report_failure_instead_of_losing_a_valid_lease(self):
        self.serve(b"x" * 1000, deque([30, 30, 30, 30]))
        run = Mock()
        with patch.object(worker, "DOWNLOAD_BACKOFF", .01), patch.object(worker, "DOWNLOAD_STALLS", 2):
            worker.process(self.site, executor(run), self.folder, self.job, self.lease)
        self.assertEqual([r for r, _ in self.requests], [None, "bytes=30-", "bytes=30-"])
        self.assertIn(worker.TRANSFER_ERROR.encode(), self.sent[0])
        self.assertFalse(self.lease.cancelled())
        run.assert_not_called()

    def test_download_deadline_and_cancellation_are_distinct(self):
        import io
        self.serve(b"x" * 1000, deque([5] * 6))
        with patch.object(worker, "DOWNLOAD_SECONDS", .04):
            with self.assertRaisesRegex(execution.TaskError, worker.TRANSFER_ERROR):
                self.site.download(self.lease, self.item, io.BytesIO())
        before = len(self.requests)
        self.lease.lost.set()
        with self.assertRaises(execution.Cancelled):
            self.site.download(self.lease, self.item, io.BytesIO())
        self.assertEqual(len(self.requests), before)
