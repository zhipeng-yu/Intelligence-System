"""Synthetic workbench fixtures. No account, external service or real CLI."""
import contextlib
import io
import json
import os
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid
import zipfile
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import pymupdf as pdf
from PIL import Image

from automation import workbench_execution as execution
from automation import workbench_files as files
from automation import workbench_worker as worker


TEST_MODELS = [
    {"id": "test-model.1", "name": "测试 A", "efforts": ["low", "xhigh", "ultra"],
     "default_effort": "xhigh", "is_default": True},
    {"id": "test-model.2", "name": "测试 B", "efforts": ["medium"],
     "default_effort": "medium", "is_default": False},
]


def picture(color="red", fmt="PNG"):
    output = io.BytesIO()
    Image.new("RGB", (123, 78), color).save(output, format=fmt)
    return output.getvalue()


def archive(members):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as book:
        for name, content in members.items():
            book.writestr(name, content)
    return stream.getvalue()


def job_with_image():
    data = picture()
    file = {"id": str(uuid.uuid4()), "name": "试题.png", "mime": "image/png", "size": len(data)}
    return ({"id": str(uuid.uuid4()), "lease": secrets.token_urlsafe(32), "thread_id": str(uuid.uuid4()),
             "messages": [{"role": "user", "content": "课堂练习", "files": [file]}]}, data)


@contextlib.contextmanager
def endpoint(job, data, lose_response=False):
    """Model one in-memory website; discard a successful reply on request."""
    key = secrets.token_urlsafe(32)
    events, uploads = [], []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, status, content, mime):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            if (self.headers.get("X-Workbench-Key") != key or self.headers.get("X-Job-Id") != job["id"]
                    or self.headers.get("X-Job-Lease") != job["lease"]
                    or self.path != worker.BASE + "files/" + job["messages"][0]["files"][0]["id"]):
                return self.reply(409, b"{}", "application/json")
            events.append("download")
            self.reply(200, data, "image/png")

        def do_POST(self):
            if self.headers.get("X-Workbench-Key") != key or not self.path.startswith(worker.BASE):
                return self.reply(401, b"{}", "application/json")
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            action = self.path.removeprefix(worker.BASE)
            if action == "heartbeat":
                body = json.loads(raw)
                events.append("online" if body["ready"] and body["demo"] else "offline")
            else:
                events.append(action)
            if action == "result":
                uploads.append((self.headers["Content-Type"], raw))
                if lose_response and len(uploads) == 1:
                    return
            payload = {"job": job} if action == "claim" else {"ok": True}
            self.reply(200, json.dumps(payload).encode(), "application/json")

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        address = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield worker.Site(address, key, True), events, uploads
        finally:
            server.shutdown()
            thread.join()


def parts(upload):
    content_type, raw = upload
    msg = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + content_type.encode() + b"\r\nMIME-Version: 1.0\r\n\r\n" + raw)
    return {part.get_param("name", header="content-disposition"): part.get_payload(decode=True)
            for part in msg.iter_parts()}


class WorkbenchTransport(unittest.TestCase):
    def test_photo_and_followup_preserve_original_and_retry_same_result(self):
        job, data = job_with_image()
        with endpoint(job, data, lose_response=True) as (site, events, uploads):
            with patch.object(worker, "HEARTBEAT", 0.1), patch.object(worker, "RENEW", 0.3):
                self.assertEqual(worker.run(site, execution.Demo(), threading.Event(), once=True), 0)
            self.assertEqual(events.count("claim"), 1)
            self.assertEqual(events.count("download"), 1)
            self.assertIn("renew", events)
            self.assertEqual(events[-1], "offline")
            self.assertEqual(len(uploads), 2)
            self.assertEqual(uploads[0], uploads[1])
            first = parts(uploads[0])
            self.assertEqual(first["status"], b"completed")
            self.assertEqual(json.loads(first["usage"]), dict(tokens=1000, complete=True, images=0))
            self.assertIn("123 × 78", first["content"].decode())
            with worker.workspace(site) as work:
                self.assertFalse(list(work.glob("job-*")))
        job["id"] = str(uuid.uuid4())
        job["lease"] = secrets.token_urlsafe(32)
        job["messages"].extend([{"role": "assistant", "content": "第一版", "files": []},
                                {"role": "user", "content": "把答案放到最后一页", "files": []}])
        with endpoint(job, data) as (site, _, uploads):
            self.assertEqual(worker.run(site, execution.Demo(), threading.Event(), once=True), 0)
            second = parts(uploads[0])
        for count, version in enumerate((first, second), start=1):
            with pdf.open(stream=version["files"], filetype="pdf") as doc:
                self.assertEqual(len(doc), count)
                self.assertIn("测试样例", doc[0].get_text())
                self.assertTrue(doc[0].get_images())
                self.assertIn("参考答案", doc[-1].get_text())
                if count == 2:
                    self.assertNotIn("参考答案", doc[0].get_text())

    def test_stdin_close_and_once_without_work(self):
        with endpoint(None, None) as (site, events, _):
            self.assertEqual(worker.run(site, execution.Demo(), threading.Event(), once=True), 0)
            self.assertEqual(events, ["online", "claim", "offline"])
            events.clear()
            env = {name: os.environ[name] for name in ("SystemRoot", "TEMP", "TMP", "PATH") if name in os.environ}
            env["WORKBENCH_WORKER_KEY"] = site.key
            cmd = [sys.executable, "-B", "-m", "automation.workbench_worker", "--demo",
                   "--base-url", f"http://127.0.0.1:{site.port}", "--exit-on-stdin-close"]
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, env=env) as child:
                for _ in range(100):
                    if "claim" in events:
                        break
                    time.sleep(0.05)
                out, error = child.communicate(b"", timeout=8)
                self.assertEqual(child.returncode, 0)
                self.assertEqual((out, error), (b"", b""))
            self.assertEqual(events[-1], "offline")

    def test_invalid_attachment_reports_failure_without_material(self):
        job, _ = job_with_image()
        data = b"malformed private test photo"
        job["messages"][0]["files"][0]["size"] = len(data)
        with endpoint(job, data) as (site, _, uploads):
            worker.run(site, execution.Demo(), threading.Event(), once=True)
            payload = parts(uploads[0])
            self.assertEqual(payload["status"], b"failed")
            self.assertEqual(json.loads(payload["usage"]), dict(tokens=0, complete=True, images=0))
            self.assertNotIn("files", payload)
            self.assertNotIn(data, payload["content"])

    def test_renewal_refused_aborts_child_without_post(self):
        job, data = job_with_image()
        with endpoint(job, data) as (site, events, _):
            real_post = site.post

            def reject_renewal(action, payload):
                if action == "renew":
                    raise worker.Rejected(409)
                return real_post(action, payload)

            with patch.object(worker, "HEARTBEAT", 0.03), patch.object(worker, "RENEW", 0.03), \
                    patch.object(site, "post", side_effect=reject_renewal):
                self.assertEqual(worker.run(site, execution.Demo(), threading.Event(), once=True), 1)
            self.assertNotIn("result", events)
            self.assertEqual(events[-1], "offline")

    def test_renewal_loop_survives_one_hour_and_retries_only_the_failed_renewal(self):
        job, _ = job_with_image()
        site, finished = Mock(), Mock()
        with patch.object(worker, "time") as clock:
            clock.monotonic.return_value = 0
            lease = worker.Lease(job, threading.Event())
            meter = lease.usage.begin()
            lease.usage.record(meter, 123)

            def advance(delay):
                self.assertLessEqual(finished.wait.call_count, 3600 // worker.RENEW + 2)
                if clock.monotonic.return_value >= 3600:
                    return True
                clock.monotonic.return_value += delay
                return False

            def renew(action, body):
                if clock.monotonic.return_value == 1800:
                    raise worker.Unavailable
                return {"token_budget": 124 if clock.monotonic.return_value >= 3600 else 500}

            finished.wait.side_effect = advance
            site.post.side_effect = renew
            worker.renew_lease(site, lease, finished)
            self.assertGreaterEqual(lease.renewed, 3600)
            self.assertFalse(lease.cancelled())
            self.assertFalse(lease.usage.exhausted())
            self.assertIn((worker.HEARTBEAT,), [c.args for c in finished.wait.call_args_list])
            for call in site.post.call_args_list:
                self.assertEqual(call.args, ("renew", {**lease.ticket, "usage": lease.usage.snapshot()}))
            lease.usage.record(meter, 124)
            self.assertTrue(lease.usage.exhausted())

    def test_late_heartbeat_cannot_overwrite_a_newer_teacher_answer_budget(self):
        job, _ = job_with_image()
        lease = worker.Lease(job, threading.Event())
        pending, release = threading.Event(), threading.Event()

        def delayed(action, body):
            pending.set()
            release.wait(3)
            return {"token_budget": 100}

        site = Mock()
        site.post.side_effect = delayed
        old = threading.Thread(target=lease.renew, args=(site,))
        old.start()
        try:
            self.assertTrue(pending.wait(2))
            check = Mock()
            check.post.return_value = {"token_budget": 0}
            lease.renew(check)
            self.assertTrue(lease.usage.exhausted())
            recent = lease.renewed
        finally:
            release.set()
            old.join(3)
        self.assertFalse(old.is_alive())
        self.assertEqual(lease.renewed, recent)
        self.assertTrue(lease.usage.exhausted())

    def test_late_renew_reply_cannot_revive_stopped_revoked_or_stale_worker(self):
        job, _ = job_with_image()
        for reason in ("stop", "lost", "stale"):
            with self.subTest(reason=reason), patch.object(worker, "time") as clock:
                clock.monotonic.return_value = 7200
                lease = worker.Lease(job, threading.Event())
                lease.started = 0
                site = Mock()

                def revoke(action, body):
                    if reason == "stale":
                        clock.monotonic.return_value += worker.LEASE_MARGIN
                    else:
                        getattr(lease, reason).set()
                    return {"ok": True}

                site.post.side_effect = revoke
                with self.assertRaises(worker.Cancelled):
                    lease.renew(site)
                site.post.assert_called_once_with("renew", lease.ticket)
                self.assertTrue(lease.cancelled())
                with self.assertRaises(worker.Cancelled):
                    lease.retry(lambda: self.fail("cancelled task attempted delivery"))

    def test_executor_losing_readiness_stops_claims_and_goes_offline(self):
        job, data = job_with_image()
        with endpoint(job, data) as (site, events, uploads):
            executor = execution.Demo()
            with patch.object(executor, "execute", side_effect=execution.ExecutorOffline):
                self.assertEqual(worker.run(site, executor, threading.Event(), once=True), 2)
            self.assertEqual(events.count("claim"), 1)
            self.assertEqual(events.count("result"), 1)
            failure = parts(uploads[0])
            self.assertEqual(failure["status"], b"failed")
            self.assertEqual(failure["content"].decode(), worker.INTERRUPTED)
            self.assertNotIn("files", failure)
            self.assertEqual(events[-1], "offline")

    def test_loopback_and_lease_boundaries(self):
        key = secrets.token_urlsafe(32)
        for url in ("http://example.org:1234", "http://127.0.0.1.evil:8080", "http://x@localhost:80",
                    "https://localhost:443", "http://127.0.0.1:8080/?dest=test"):
            with self.assertRaises(ValueError):
                worker.Site(url, key, True)
        job, _ = job_with_image()
        lease = worker.Lease(job, threading.Event())
        lease.renewed -= worker.LEASE_MARGIN
        with self.assertRaises(execution.Cancelled):
            lease.retry(lambda: self.fail("expired lease attempted transfer"))
        job["lease"] = "short"
        with self.assertRaises(ValueError):
            worker.Lease(job, threading.Event())

    def test_only_catalog_pairs_are_permitted_and_heartbeat_does_not_clear_on_shutdown(self):
        key = secrets.token_urlsafe(32)
        for demo in (True, False):
            site = worker.Site("http://127.0.0.1:8000" if demo else "https://test.invalid", key, demo)
            with patch.object(site, "post") as call:
                site.heartbeat(True, TEST_MODELS)
                self.assertEqual(call.call_args.args[1], {"demo": demo, "ready": True, "catalog": TEST_MODELS,
                                                         "parallel": 1, **({"metered": True, "points": True} if demo else {})})
                site.heartbeat(False)
                self.assertEqual(call.call_args.args[1], {"demo": demo, "ready": False})
        for model, effort in (("--other", "low"), ("test-model.1", "high\nextra"),
                              ("test model", "medium"), ("unapproved", "xhigh"), ("default", 42),
                              ("test-model.2", "ultra"), ("test-model.1", "medium"),
                              ("test-model.1", "default")):
            with self.assertRaises(execution.TaskError):
                execution.resolve_options(TEST_MODELS, model, effort)
        with tempfile.TemporaryDirectory() as tmp:
            host = execution.IsolatedHost()
            runner = execution.Codex(host)
            with patch.object(runner, "ready", return_value=True), \
                    patch.object(host, "authorized_and_isolated", return_value=True), \
                    patch.object(host, "run", return_value=b'{"content":"ok","files":[]}') as command:
                with self.assertRaises(execution.TaskError):
                    runner.execute(Path(tmp), [], lambda: False)
                command.assert_not_called()
                host._discovered = TEST_MODELS
                runner.execute(Path(tmp), [], lambda: False)
                argv = command.call_args.args[1]
                self.assertEqual(argv[argv.index("--model") + 1], "test-model.1")
                self.assertIn('model_reasoning_effort="xhigh"', argv)
                host._discovered = [dict(TEST_MODELS[0], efforts=[], default_effort="default")]
                runner.execute(Path(tmp), [], lambda: False)
                self.assertNotIn("-c", command.call_args.args[1])

    def test_retry_discovery_on_startup_before_accepting_work(self):
        with endpoint(None, None) as (site, events, _):
            executor = Mock(demo=False, catalog=TEST_MODELS)
            executor.refresh_models.side_effect = [TimeoutError(), None]
            stop = threading.Event()
            def claim(action, body):
                self.assertEqual(executor.refresh_models.call_count, 2)
                stop.set()
                return {"job": None}
            with patch.object(worker, "MODEL_RETRY", 0.01), patch.object(site, "heartbeat") as beat, \
                    patch.object(site, "post", side_effect=claim):
                self.assertEqual(worker.run(site, executor, stop), 0)
            self.assertEqual([call.args for call in beat.call_args_list], [(False,), (True, TEST_MODELS), (False,)])

    def test_refresh_interval_and_retry_preserve_previous_catalog_until_complete(self):
        host = execution.IsolatedHost()
        host.profile = Path("synthetic")
        executor = execution.Codex(host)
        updated = [dict(TEST_MODELS[1], is_default=True)]
        delays = []
        previous = []
        stop = Mock()
        stop.is_set.return_value = False
        def wait(seconds):
            delays.append(seconds)
            previous.append(executor.catalog)
            return len(delays) == 4
        stop.wait.side_effect = wait
        with tempfile.TemporaryDirectory() as tmp, patch.object(host, "authorized_and_isolated", return_value=True), \
                patch.object(host, "signed_in", return_value=True), \
                patch.object(execution, "discover", side_effect=[TEST_MODELS, TimeoutError, [], updated]):
            self.assertTrue(worker.refresh_catalog(executor, tmp, stop))
            worker.watch_catalog(executor, tmp, stop)
            self.assertEqual(delays, [1800, 60, 60, 1800])
            self.assertEqual(previous, [TEST_MODELS, TEST_MODELS, TEST_MODELS, updated])
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_signed_out_refresh_stops_claims_without_publishing_a_builtin_catalog(self):
        host = execution.IsolatedHost()
        host._discovered = TEST_MODELS
        stop = threading.Event()
        with tempfile.TemporaryDirectory() as tmp, patch.object(host, "signed_in", return_value=False), \
                patch.object(execution, "discover") as discover:
            self.assertFalse(worker.refresh_catalog(execution.Codex(host), tmp, stop))
            discover.assert_not_called()
            self.assertTrue(stop.is_set())
            self.assertEqual(host.catalog, TEST_MODELS)
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_removed_selection_never_executes_or_downloads_teacher_files(self):
        job, data = job_with_image()
        job.update(model="test-model.2", effort="ultra")
        with endpoint(job, data) as (site, events, uploads):
            executor = execution.Demo()
            executor.catalog = TEST_MODELS
            with patch.object(executor, "execute") as run:
                self.assertEqual(worker.run(site, executor, threading.Event(), once=True), 0)
                run.assert_not_called()
            self.assertNotIn("download", events)
            self.assertEqual(parts(uploads[0])["content"].decode(), execution.OPTION_ERROR)

    def test_full_5000_mib_stream_counter_never_allocates_a_whole_file(self):
        # A virtual response and counting destination exercise every read/write
        # without reserving 5 GiB of memory or disk on the test machine.
        self.assertEqual(execution.LIMIT, 5000 * 1024 * 1024)
        job, _ = job_with_image()
        lease = worker.Lease(job, threading.Event())
        site = worker.Site("http://127.0.0.1:8000", secrets.token_urlsafe(32), True)
        response = Mock(status=200)
        response.headers.get_content_type.return_value = "text/plain"
        response.getheader.return_value = str(execution.LIMIT)
        site.connection = Mock()
        site.connection.return_value.getresponse.return_value = response
        position = 0
        block = b"x" * worker.READ_BUFFER

        def read(size):
            self.assertLessEqual(size, 256 * 1024)
            return block if position < execution.LIMIT else b""

        def write(chunk):
            nonlocal position
            position += len(chunk)

        response.read = read
        sink = Mock()
        sink.write = write
        site.download(lease, {"size": execution.LIMIT, "id": "synthetic", "mime": "text/plain"}, sink)
        self.assertEqual(position, execution.LIMIT)
        self.assertEqual(site.connection.return_value.request.call_args.args[0], "GET")

    def test_large_claim_and_ordered_chunk_upload_retry_and_cleanup(self):
        job, _ = job_with_image()
        lease = worker.Lease(job, threading.Event())
        site = worker.Site("http://127.0.0.1:8000", secrets.token_urlsafe(32), True)
        response = Mock(status=200)
        response.read.return_value = b'{"job":null}' + b' ' * (7 * 1024 * 1024)
        with patch.object(site, "connection") as create:
            create.return_value.getresponse.return_value = response
            self.assertIsNone(site.post("claim", {})["job"])
            response.read.assert_called_once_with()

        created, sent, revoked = [], [], []
        fail = False

        def receive(action, body, headers, *, method="POST"):
            self.assertEqual(headers["X-Job-Id"], job["id"])
            self.assertEqual(headers["X-Job-Lease"], job["lease"])
            if action == "uploads":
                self.assertEqual(method, "POST")
                self.assertTrue(json.loads(body)["name"].endswith(".txt"))
                created.append(str(uuid.uuid4()))
                return {"id": created[-1], "part_size": 8 * 1024 * 1024}
            if method == "PUT":
                if fail:
                    raise worker.Rejected(409)
                self.assertTrue(action.startswith("uploads/" + created[-1] + "?part="))
                sent.append((int(action.split("=")[-1]), len(body), body[-1]))
                if len(sent) == 1:
                    raise worker.Unavailable
            elif method == "DELETE":
                revoked.append(action.split("/")[-1])
            else:
                self.assertEqual(action, "uploads/" + created[-1])
                self.assertEqual(json.loads(body), {})
            return {"ok": True}

        site.request = receive
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp).resolve() / "out"
            out.mkdir()
            big = out / "large.txt"
            with big.open("wb") as target:
                for _ in range(50):
                    target.write(b"a" * 1024 * 1024)
                target.write(b"z")
            content, outputs = execution.collect(out.parent, {"content": "ok", "files": [big.name]}, lease.cancelled)
            body, headers = worker.result_body(site, lease, content, outputs)
            self.assertEqual(sent[0], sent[1])
            self.assertEqual([n for n, _, _ in sent], [1, 1, 2, 3, 4, 5, 6, 7])
            self.assertEqual(sent[-1], (7, 2 * 1024 * 1024 + 1, ord("z")))
            self.assertEqual(json.loads(parts((headers["Content-Type"], body))["upload_ids"]), created)
            created.clear()
            names = [f"test{i}.txt" for i in range(6)]
            for name in names:
                (out / name).write_bytes(b"test")
            content, outputs = execution.collect(out.parent, {"content": "ok", "files": names}, lease.cancelled)
            body, headers = worker.result_body(site, lease, content, outputs)
            form = parts((headers["Content-Type"], body))
            self.assertEqual(len(created), 6)
            self.assertEqual(json.loads(form["upload_ids"]), created)
            self.assertNotIn("files", form)
            fail = True
            with self.assertRaises(worker.Rejected):
                worker.result_body(site, lease, content, outputs)
            self.assertEqual(revoked, created[-1:])


class WorkbenchExecution(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        (self.root / "in").mkdir()
        (self.root / "out").mkdir()
        self.stop = threading.Event()

    def test_windows_cli_disabled_without_provisioning(self):
        engine = execution.Codex()
        with patch.object(subprocess, "Popen") as child:
            self.assertFalse(engine.ready(self.root))
            with self.assertRaises(execution.Cancelled):
                engine.execute(self.root, [], self.stop.is_set)
            child.assert_not_called()

    def test_dedicated_installation_policy_is_bound_to_site_identity_and_time(self):
        site = "https://workbench.test"
        host = execution.IsolatedHost(site)
        policy = dict(site=site, isolated=True, worker_sid="test-id", approved_until=201)
        self.assertTrue(host.permits(policy, "test-id", 200))
        self.assertTrue(host.permits({**policy, "models": ["test-a", "test.2"]}, "test-id", 200))
        for models in ("test", ["default"], ["--resume"], ["a", "a"], ["a" * 65], [None],
                       [f"test-{i}" for i in range(33)]):
            self.assertFalse(host.permits({**policy, "models": models}, "test-id", 200))
        for changes in ({"site": site + ".invalid"}, {"isolated": False}, {"worker_sid": "other"},
                        {"approved_until": 200}, {"approved_until": "201"}):
            self.assertFalse(host.permits({**policy, **changes}, "test-id", 200))
        self.assertFalse(execution.IsolatedHost().permits(policy, "test-id", 200))
        host._discovered = TEST_MODELS
        self.assertEqual(host.catalog, TEST_MODELS)
        host.models = ()
        self.assertEqual(host.catalog, TEST_MODELS[:1])
        host.models = ("test-model.2", "not-installed")
        self.assertEqual(host.catalog, [dict(TEST_MODELS[1], is_default=True)])
        host.models = ("removed",)
        self.assertEqual(host.catalog, [])
        self.assertFalse(TEST_MODELS[1]["is_default"])
        if os.name == "nt":
            path = self.root / "synthetic.txt"
            path.write_text("test")
            self.assertFalse(host.protected(path))
            self.assertFalse(host.protected(self.root))

    def test_private_cli_pipe_without_real_codex(self):
        host = execution.IsolatedHost()
        host.profile = self.root / "private-test"
        host.profile.mkdir()
        host.models = ("test-model.1",)
        host._discovered = TEST_MODELS
        host.command = (sys.executable, "-I", "-B", "-c", """
import json, os, pathlib, sys
assert 'WORKBENCH_WORKER_KEY' not in os.environ and 'OPENAI_API_KEY' not in os.environ
assert pathlib.Path(os.environ['CODEX_HOME']).parent == pathlib.Path.cwd()
assert not (pathlib.Path(os.environ['CODEX_HOME']) / "config.toml").exists()
assert 'cli_auth_credentials_store="keyring"' in sys.argv
if sys.argv[-2:] == ["login", "status"]:
    sys.exit(0)
assert 'exec' in sys.argv and '--ephemeral' in sys.argv and '--no-subagents' in sys.argv
assert '--image' in sys.argv and 'workspace-write' in sys.argv
assert sys.argv[sys.argv.index('--model') + 1] == 'test-model.1'
assert sys.argv[sys.argv.index('model_reasoning_effort="xhigh"') - 1] == '-c'
assert 'private-request' in sys.stdin.buffer.read().decode()
pathlib.Path('out/test.txt').write_text('sample', encoding='utf8')
print(json.dumps({'content':'ok', 'files':['test.txt']}))
""")
        job, data = job_with_image()
        job["messages"][0]["content"] = "private-request"
        stop = self.stop.is_set
        messages = execution.prepare(job["messages"], self.root, lambda _, f: f.write(data), stop, demo=False)
        self.assertEqual(messages[0]["files"][0]["path"], "in/user-1.png")
        with patch.object(host, "authorized_and_isolated", return_value=True), \
                patch.dict(os.environ, WORKBENCH_WORKER_KEY="synthetic", OPENAI_API_KEY="synthetic"):
            reply = execution.Codex(host).execute(self.root, messages, stop, model="test-model.1", effort="xhigh")
        content, outputs = execution.collect(self.root, reply, stop)
        self.assertEqual(content, "ok")
        self.assertEqual(outputs, [execution.Output(self.root / "out/test.txt", "text/plain", 6)])
        self.assertEqual(outputs[0].path.read_bytes(), b"sample")

    def test_stop_or_timeout_kills_test_child(self):
        argv = [sys.executable, "-I", "-B", "-c", "import time; time.sleep(10)"]
        timeout = time.monotonic() + 0.2
        with self.assertRaises(execution.Cancelled):
            execution.communicate(self.root, argv, {}, b"", lambda: time.monotonic() > timeout, 5, "failed")
        with self.assertRaisesRegex(execution.TaskError, "超时"):
            execution.communicate(self.root, argv, {}, b"", lambda: False, 0.15, "failed")

    def test_names_and_output_boundaries(self):
        msg = [{"role": "user", "content": "", "files": [
            {"id": "a", "name": "AGENTS.md", "mime": "text/markdown", "size": 3},
            {"id": "b", "name": "AGENTS.md", "mime": "text/markdown", "size": 3}]}]
        execution.prepare(msg, self.root, lambda f, stream: stream.write(f["id"].encode() * 3),
                          self.stop.is_set, demo=True)
        self.assertEqual((self.root / "in/user-1.md").read_bytes(), b"aaa")
        self.assertEqual((self.root / "in/user-2.md").read_bytes(), b"bbb")
        self.assertFalse((self.root / "in/AGENTS.md").exists())
        outside = self.root / "outside.txt"
        outside.write_text("do not publish", encoding="utf-8")
        os.link(outside, self.root / "out/link.txt")
        for name in ("../outside.txt", r"..\outside.txt", "NUL.txt", "link.txt", "a.exe", "abc.txt:bad.txt"):
            with self.assertRaises(execution.TaskError):
                execution.collect(self.root, {"content": "ok", "files": [name]}, self.stop.is_set)
        with self.assertRaises(execution.TaskError):
            execution.collect(self.root, {"content": "ok", "files": ["a.txt"] * 501}, self.stop.is_set)

    def test_500_attachments_and_readable_demo_summary(self):
        items = [{"id": str(i), "name": "同名.txt", "mime": "text/plain", "size": 3} for i in range(500)]
        stop = self.stop.is_set

        def prepare(batch):
            messages = [{"role": "user", "content": "请导出 PNG", "files": batch}]
            return execution.prepare(messages, self.root, lambda item, out: out.write(item["id"].zfill(3).encode()),
                                     stop, demo=True)

        for invalid in (items + items[:1], [{**items[0], "size": execution.LIMIT + 1}],
                        [{**items[0], "size": execution.LIMIT}, items[-1]]):
            with self.assertRaises(execution.TaskError):
                prepare(invalid)
        prepared = prepare(items)
        self.assertEqual((self.root / "in/user-500.txt").read_bytes(), b"499")
        reply = execution.Demo().execute(self.root, prepared, stop)
        self.assertIn("- **已读取**", reply["content"])
        self.assertIn("每页 1190 × 1684 像素", reply["content"])
        with pdf.open(self.root / "out" / reply["files"][0]) as doc:
            text = doc[0].get_text()
            self.assertIn("另有 496 个附件未展开", text)
            self.assertIn("003", text)
            self.assertNotIn("499", text)

    def test_images_scan_and_text_formats_are_data(self):
        for ext, fmt in files.IMAGES.items():
            path = self.root / ("item." + ext)
            path.write_bytes(picture("blue", fmt))
            self.assertIn("123 × 78", files.inspect_file(path)[0])
        vector = self.root / "input.svg"
        vector.write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
        self.assertEqual(files.inspect_file(vector), ("SVG", None))
        for ext in execution.FORMATS.keys() - files.IMAGES.keys() - files.OFFICE.keys() - files.MEDIA - {"pdf", "zip", "svg"}:
            path = self.root / ("input." + ext)
            path.write_text('{"marker": 37}' if ext == "json" else "marker = 37", encoding="utf8")
            self.assertIn("marker", files.inspect_file(path)[0])
        for scanned in (True, False):
            path = self.root / f"source-{scanned}.pdf"
            with pdf.open() as doc:
                page = doc.new_page()
                if scanned:
                    page.insert_image(page.rect, stream=picture())
                else:
                    page.insert_text((60, 60), "marker")
                doc.save(path)
            detail, thumb = files.inspect_file(path)
            self.assertTrue(thumb)
            self.assertEqual("marker" in detail, not scanned)

    def test_office_and_bounded_archive_reading(self):
        common = {"[Content_Types].xml": "<Types/>"}
        word = archive({**common, "word/document.xml": '<document xmlns="a"><t>语文</t></document>'})
        excel = archive({**common, "xl/workbook.xml": '<workbook xmlns="a"><sheet/></workbook>',
                         "xl/worksheets/sheet1.xml": '<worksheet xmlns="a"><c><v>37</v></c></worksheet>'})
        ppt = archive({**common, "ppt/presentation.xml": '<presentation xmlns="a"/>',
                       "ppt/slides/slide1.xml": '<slide xmlns="a"><t>数学</t></slide>'})
        for ext, data, marker in (("docx", word, "语文"), ("xlsx", excel, "37"), ("pptx", ppt, "数学"),
                                  ("zip", archive({"lesson.docx": word}), "lesson.docx")):
            path = self.root / ("lesson." + ext)
            path.write_bytes(data)
            self.assertIn(marker, files.inspect_file(path)[0])
        for member in ("../lesson.txt", "nested.zip", "bad.docx", "/root.txt", "a/b.txt"):
            with self.assertRaises((ValueError, zipfile.BadZipFile)):
                # ZipInfo normalizes backslashes when constructed on Windows.
                data = archive({member: b"data"}).replace(b"a/b.txt", rb"a\b.txt")
                files.archive(io.BytesIO(data), "zip")
        with self.assertRaises(ValueError):
            files.archive(io.BytesIO(archive({"lesson.docx": word})), "zip", {"entries": 2, "bytes": 2048})


if __name__ == "__main__":
    unittest.main()
