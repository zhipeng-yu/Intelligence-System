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
from unittest.mock import patch

import pymupdf as pdf
from PIL import Image

from automation import workbench_execution as execution
from automation import workbench_files as files
from automation import workbench_worker as worker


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
            env = {**os.environ, "WORKBENCH_WORKER_KEY": site.key}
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

    def test_executor_losing_readiness_stops_claims_and_goes_offline(self):
        job, data = job_with_image()
        with endpoint(job, data) as (site, events, _):
            executor = execution.Demo()
            with patch.object(executor, "execute", side_effect=execution.ExecutorOffline):
                self.assertEqual(worker.run(site, executor, threading.Event(), once=True), 2)
            self.assertEqual(events.count("claim"), 1)
            self.assertNotIn("result", events)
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
        for changes in ({"site": site + ".invalid"}, {"isolated": False}, {"worker_sid": "other"},
                        {"approved_until": 200}, {"approved_until": "201"}):
            self.assertFalse(host.permits({**policy, **changes}, "test-id", 200))
        self.assertFalse(execution.IsolatedHost().permits(policy, "test-id", 200))
        if os.name == "nt":
            path = self.root / "synthetic.txt"
            path.write_text("test")
            self.assertFalse(host.protected(path))
            self.assertFalse(host.protected(self.root))

    def test_private_cli_pipe_without_real_codex(self):
        host = execution.IsolatedHost()
        host.profile = self.root / "private-test"
        host.profile.mkdir()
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
assert 'private-request' in sys.stdin.buffer.read().decode()
pathlib.Path('out/test.txt').write_text('sample', encoding='utf8')
print(json.dumps({'content':'ok', 'files':['test.txt']}))
""")
        job, data = job_with_image()
        job["messages"][0]["content"] = "private-request"
        stop = self.stop.is_set
        messages = execution.prepare(job["messages"], self.root, lambda _: data, stop, demo=False)
        self.assertEqual(messages[0]["files"][0]["path"], "in/user-1.png")
        with patch.object(host, "authorized_and_isolated", return_value=True), \
                patch.dict(os.environ, WORKBENCH_WORKER_KEY="synthetic", OPENAI_API_KEY="synthetic"):
            reply = execution.Codex(host).execute(self.root, messages, stop)
        self.assertEqual(execution.collect(self.root, reply, stop), ("ok", [("test.txt", "text/plain", b"sample")]))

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
        execution.prepare(msg, self.root, lambda f: f["id"].encode() * 3, self.stop.is_set, demo=True)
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
            execution.collect(self.root, {"content": "ok", "files": ["a.txt"] * 6}, self.stop.is_set)

    def test_images_scan_and_text_formats_are_data(self):
        for ext, fmt in files.IMAGES.items():
            path = self.root / ("item." + ext)
            path.write_bytes(picture("blue", fmt))
            self.assertIn("123 × 78", files.inspect_file(path)[0])
        for ext in execution.FORMATS.keys() - files.IMAGES.keys() - files.OFFICE.keys() - {"pdf", "zip"}:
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
