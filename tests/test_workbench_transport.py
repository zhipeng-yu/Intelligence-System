"""Synthetic desktop transport. The socket boundary is stubbed before any network I/O."""
import io
from functools import partial
from pathlib import Path
import secrets
import ssl
import tempfile
import threading
import unittest
import uuid
import urllib.request
from unittest.mock import Mock, patch

from automation import workbench_worker as worker
from automation.workbench_desktop import ORIGIN
from automation.workbench_current_login import local_environment


def response(data=b'{"ok":true}'):
    return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(data) + data)


def sent(sock):
    return b"".join(call.args[0] for call in sock.sendall.call_args_list)


class Transport(unittest.TestCase):
    def setUp(self):
        self.lease = worker.Lease({"id": str(uuid.uuid4()), "lease": secrets.token_urlsafe(32)},
                                  threading.Event())
        self.key = secrets.token_urlsafe(32)
        with patch.object(worker.os, "name", "nt"):
            self.site = worker.Site(ORIGIN, self.key, False, desktop=True)
        self.addCleanup(self.site.close)
        self.registry = self.enterContext(patch.object(urllib.request, "getproxies_registry",
                                                      create=True, return_value={"https": "http://localhost:8080"}))
        self.raw = Mock()
        self.raw.makefile.return_value = response(b"")
        self.dial = self.enterContext(patch.object(worker.socket, "create_connection", return_value=self.raw))
        self.tls = Mock()
        self.tls.makefile.return_value = response()
        self.wrap = self.enterContext(patch.object(self.site.origin.context, "wrap_socket", return_value=self.tls))
        self.direct = self.enterContext(patch.object(self.site.origin, "connect"))
        self.direct.return_value.makefile.return_value = response()

    def test_only_exact_loopback_http_proxy_from_windows_https_setting(self):
        for value, address in (("http://127.0.0.1:80", "127.0.0.1"),
                               ("HTTP://LOCALHOST:80/", "127.0.0.1"), ("http://[::1]:80", "::1")):
            self.registry.return_value = {"https": value}
            self.assertEqual(worker._desktop_proxy(), (address, 80))
        for value in ("https://localhost:80", "http://127.0.0.1:0", "http://[::1]:65536",
                      "http://invalid:8080", "http://localhost:8080/path", "http://user@127.0.0.1:80",
                      "http://localhost:80?x", "http://[::1]x:80", "http://localhost:80#x",
                      "http://127.0.0.2:80", "http://127.0.0.1.evil:8080", "http://localhost:\n80"):
            self.registry.return_value = {"https": value}
            self.assertIsNone(worker._desktop_proxy(), value)
        self.registry.return_value = {"http": "http://127.0.0.1:80"}
        with patch.dict(worker.os.environ, {"HTTPS_PROXY": "http://127.0.0.1:80"}):
            self.assertIsNone(worker._desktop_proxy())

    def test_windows_proxy_inherited_only_by_current_login_child(self):
        parent = {"NO_PROXY": "intranet,localhost", "PATH": "original"}
        with patch.object(worker.os, "environ", parent):
            env = local_environment(Path("."))
            self.assertEqual(env["HTTPS_PROXY"], "http://127.0.0.1:8080")
            self.assertEqual(env["NO_PROXY"], "intranet,localhost,127.0.0.1,::1")
            self.assertEqual(env["PATH"], "original")
            self.assertNotIn("HTTPS_PROXY", parent)
            self.registry.return_value = {"https": "http://[::1]:7890"}
            self.assertEqual(local_environment(Path("."))["HTTPS_PROXY"], "http://[::1]:7890")
            self.registry.return_value = {}
            env = local_environment(Path("."))
            self.assertNotIn("HTTPS_PROXY", env)
            self.assertEqual(env["NO_PROXY"], "intranet,localhost")

    def test_current_login_respects_explicit_proxy_and_bypass(self):
        for key in ("HTTPS_PROXY", "ALL_PROXY"):
            original = {key: "http://explicit.invalid", "NO_PROXY": "*"}
            with patch.object(worker.os, "environ", original):
                env = local_environment(Path("."))
                self.assertEqual({k: v for k, v in env.items() if k.endswith("_PROXY")}, original)
        self.registry.assert_not_called()

    def test_non_desktop_never_consults_registry(self):
        with self.assertRaises(ValueError):
            worker.Site("https://other.invalid", self.key, False, desktop=True)
        for url, demo in ((ORIGIN, False), ("http://localhost:8080", True)):
            site = worker.Site(url, self.key, demo)
            with patch.object(site, "connection"):
                if site.origin:
                    site.origin.connect = Mock()
                site._borrow(3).close()
            site.close()
        self.registry.assert_not_called()

    def test_only_public_destination_before_tls_and_reuse_for_same_route(self):
        self.assertEqual(self.site.origin.context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(self.site.origin.context.check_hostname)
        self.tls.makefile.side_effect = [response(), response()]
        with patch.object(worker.select, "select", return_value=([], [], [])):
            self.site.request("renew", b"{}", self.lease.headers)
            # A concurrent connection failure must not evict this good tunnel.
            self.site.proxy_retry = worker.time.monotonic() + 5
            self.site.heartbeat(False)
        self.assertEqual(self.dial.call_count, 1)
        self.assertEqual(self.dial.call_args.args[0], ("127.0.0.1", 8080))
        host = self.site.host.encode()
        self.assertEqual(sent(self.raw), b"CONNECT " + host + b":443 HTTP/1.1\r\nHost: " + host + b":443\r\n\r\n")
        self.wrap.assert_called_once_with(self.raw, server_hostname=self.site.host)
        private = sent(self.tls)
        self.assertEqual(private.count(b"Host: " + host + b"\r\n"), 2)
        for name, value in {**self.lease.headers, "X-Workbench-Key": self.key}.items():
            self.assertIn(f"{name}: {value}\r\n".encode(), private)
        self.direct.assert_not_called()
        self.registry.return_value = {}
        self.site.heartbeat(False)
        self.tls.close.assert_called()
        self.direct.assert_called_once()

    def test_tunnel_certificate_failure_falls_back_before_request_and_recovers(self):
        self.wrap.side_effect = ssl.SSLCertVerificationError()
        self.site.heartbeat(False)
        self.direct.assert_called_once()
        self.assertNotIn(self.key.encode(), sent(self.raw))
        self.assertEqual(sent(self.direct.return_value).count(b"POST "), 1)
        self.raw.makefile.return_value = response(b"")
        self.wrap.side_effect = None
        self.site.request("result", b"{}", self.lease.headers)
        self.direct.return_value.close.assert_called()
        self.assertEqual(sent(self.tls).count(b"POST "), 1)

    def test_late_tunnel_is_closed_and_only_direct_request_is_sent(self):
        release, closed = threading.Event(), threading.Event()
        self.tls.close.side_effect = closed.set

        def slow_handshake(*args, **kwargs):
            release.wait(3)
            return self.tls

        self.wrap.side_effect = slow_handshake
        try:
            with patch.object(worker, "CONNECT_TIMEOUT", 0.2):
                self.site.heartbeat(False)
            self.direct.assert_called_once()
            self.assertEqual(sent(self.direct.return_value).count(b"POST "), 1)
        finally:
            release.set()
        self.assertTrue(closed.wait(1))
        self.tls.sendall.assert_not_called()

    def test_uncertain_write_never_falls_back_after_sending(self):
        self.tls.makefile.return_value = io.BytesIO()
        with self.assertRaises(worker.Unavailable):
            self.site.request("uploads", b"{}", self.lease.headers)
        self.assertEqual(sent(self.tls).count(b"POST "), 1)
        self.direct.assert_not_called()
        self.tls.close.assert_called_once()

    def test_file_delivery_uses_one_fixed_length_request_in_bounded_writes(self):
        data = secrets.token_bytes(3 * worker.UPLOAD_BUFFER + 17)
        worker._deliver(self.site, self.lease, "result", data, self.lease.headers)
        headers, payload = sent(self.tls).split(b"\r\n\r\n", 1)
        self.assertIn(b"Content-Length: %d" % len(data), headers)
        self.assertNotIn(b"Transfer-Encoding", headers)
        self.assertEqual(payload, data)
        self.assertLessEqual(max(len(c.args[0]) for c in self.tls.sendall.call_args_list), worker.UPLOAD_BUFFER)

    def test_last_part_retries_only_its_bytes_and_completes_once_on_the_same_lease(self):
        uid = str(uuid.uuid4())
        self.site.request = Mock(side_effect=[
            {"id": uid, "part_size": 2, "inline_finish": True}, {"ok": True},
            worker.Unavailable, {"ok": True, "ready": True}
        ])
        ids = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "example.txt"
            path.write_bytes(b"abc")
            worker.stage(self.site, self.lease, Mock(path=path, mime="text/plain", size=3), ids)
        self.assertEqual(ids, [uid])
        calls = self.site.request.call_args_list
        self.assertEqual([c.args[0] for c in calls], ["uploads", f"uploads/{uid}?part=1"] +
                         [f"uploads/{uid}?part=2&finish=1"] * 2)
        self.assertEqual(calls[-1], calls[-2])
        self.assertEqual(calls[-1].args[1], b"c")

    def test_part_retry_restarts_same_bytes_and_lost_lease_stops_mid_body(self):
        data = secrets.token_bytes(2 * worker.UPLOAD_BUFFER + 1)
        attempts = []

        def put(action, body, headers, method):
            attempts.append(next(body))
            if len(attempts) == 1:
                raise worker.Unavailable
            self.lease.lost.set()
            next(body)

        self.site.request = put
        with self.assertRaises(worker.Cancelled):
            worker._deliver(self.site, self.lease, "uploads/test?part=1", data, self.lease.headers, method="PUT")
        self.assertEqual(attempts, [data[:worker.UPLOAD_BUFFER]] * 2)

    def test_historical_download_started_two_hours_into_a_live_turn(self):
        self.lease.started -= 2 * 60 * 60
        data = b"historical file"
        item = {"id": "synthetic", "size": len(data), "mime": "text/plain"}
        self.tls.makefile.return_value = io.BytesIO(
            b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: %d\r\n\r\n" % len(data) + data)
        target = io.BytesIO()
        self.site.download(self.lease, item, target)
        self.assertEqual(target.getvalue(), data)
        self.assertEqual(sent(self.tls).count(b"GET "), 1)

    def test_download_can_cross_multiple_windows_with_progress_but_stalls_are_bounded(self):
        item = {"id": "synthetic", "size": 100 * 1024 * 1024}
        start = self.lease.started
        with patch.object(worker.time, "monotonic", return_value=start) as clock:
            def receive(*args, transfer, **kwargs):
                _, sink, _, check = transfer
                for n in (1, 2, 3):
                    clock.return_value = self.lease.renewed = start + n * 1200
                    sink.seek(n * 16 * 1024 * 1024)
                    self.assertFalse(check())
                clock.return_value = self.lease.renewed = start + 4800
                check()

            self.site.request = receive
            with self.assertRaisesRegex(worker.TaskError, worker.TRANSFER_ERROR):
                self.site.download(self.lease, item, io.BytesIO())

    def test_slow_download_still_expires_without_progress(self):
        item = {"id": "synthetic", "size": 11 * 1024 * 1024}
        start = self.lease.started
        with patch.object(worker.time, "monotonic", return_value=start) as clock:
            def receive(*args, transfer, **kwargs):
                check = transfer[-1]
                clock.return_value = self.lease.renewed = start + 720
                self.assertFalse(check())
                clock.return_value = self.lease.renewed = start + 20 * 60
                check()

            self.site.request = receive
            with self.assertRaisesRegex(worker.TaskError, worker.TRANSFER_ERROR):
                self.site.download(self.lease, item, io.BytesIO())

    def test_only_switch_slow_direct_stream_after_verified_tunnel_and_keep_prefix(self):
        data = b"x" * (2 * 1024 * 1024)
        item = {"mime": "text/plain", "size": len(data)}
        for available in (True, False):
            reply = worker.http.client.HTTPResponse(Mock(makefile=Mock(return_value=io.BytesIO(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nContent-Length: %d\r\n\r\n" % len(data) + data
            ))))
            reply.begin()
            target = io.BytesIO()
            recover = Mock(return_value=available)
            with patch.object(worker.time, "monotonic", side_effect=[0] + [6] * 8):
                if available:
                    with self.assertRaises(worker.Unavailable):
                        worker._receive(reply, item, target, 0, lambda: False, recover=recover)
                    self.assertEqual(target.getvalue(), data[:worker.READ_BUFFER])
                else:
                    worker._receive(reply, item, target, 0, lambda: False, recover=recover)
                    self.assertEqual(target.getvalue(), data)
            recover.assert_called_once()
            reply.close()

    def test_slow_small_get_reserves_verified_socket_and_resumes_exact_prefix(self):
        data = secrets.token_bytes(2 * worker.READ_BUFFER)
        cut = worker.READ_BUFFER
        item = {"id": "small", "mime": "text/plain", "size": len(data)}

        def reply(prefix, content):
            raw = prefix + b"Content-Type: text/plain\r\nContent-Length: %d\r\n\r\n" % len(content) + content
            res = worker.http.client.HTTPResponse(Mock(makefile=Mock(return_value=io.BytesIO(raw))))
            res.begin()
            self.addCleanup(res.close)
            return res

        for mode in ("ok", "bad-range", "cancel", "server-ignored-range"):
            target = io.BytesIO()
            direct = Mock(host=self.site.host)
            direct.getresponse.return_value = reply(b"HTTP/1.1 200 OK\r\n", data)
            tunnel = Mock()
            start = cut + int(mode == "bad-range")
            tunnel.getresponse.return_value = reply(
                b"HTTP/1.1 206 Partial Content\r\nContent-Range: bytes %d-%d/%d\r\n" %
                (start, len(data)-1, len(data)), data[cut:])
            if mode == "server-ignored-range":
                tunnel.getresponse.return_value = reply(b"HTTP/1.1 200 OK\r\n", data)
            check = Mock(side_effect=[False, mode == "cancel", False, False])
            with patch.object(self.site, "_borrow", return_value=direct), \
                    patch.object(self.site, "_recover_tunnel", return_value=tunnel), \
                    patch.object(worker.time, "monotonic", side_effect=[0, 4, 5, 6, 7]):
                def receive():
                    self.site.request("files/small", None, self.lease.headers, method="GET",
                                      transfer=(item, target, 0, check))
                if mode == "cancel":
                    with self.assertRaises(worker.Cancelled):
                        receive()
                    tunnel.request.assert_not_called()
                    tunnel.close.assert_called()
                    continue
                if mode == "bad-range":
                    with self.assertRaises(worker.TaskError):
                        receive()
                    self.assertEqual(target.getvalue(), data[:cut])
                    tunnel.close.assert_called()
                else:
                    receive()
                    self.assertEqual(target.getvalue(), data)
                self.assertEqual(tunnel.request.call_args.kwargs["headers"]["Range"], f"bytes={cut}-")
                self.assertEqual(direct.request.call_count, 1)
                self.assertEqual(tunnel.request.call_count, 1)
                direct.close.assert_called()

    def test_batch_has_four_independent_streams_and_keeps_original_order(self):
        files = [{"id": str(i), "name": "same.txt", "mime": "text/plain", "size": 1} for i in range(8)]
        messages = [{"role": "user", "content": "test", "files": files}]
        four = threading.Barrier(4, timeout=3)

        def load(item, target):
            four.wait()
            target.write(item["id"].encode())

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "in").mkdir()
            batch = partial(self.site.download_batch, self.lease)
            prepared = worker.prepare(messages, root, load, self.lease.cancelled, demo=False, batch=batch)
            self.assertEqual([int((root / f["path"]).read_text()) for f in prepared[0]["files"]], list(range(8)))

    def test_batch_stops_and_joins_siblings_before_reporting_original_failure(self):
        entered = threading.Barrier(4, timeout=3)
        finished = []

        def receive(number, item):
            entered.wait()
            if number == 0:
                raise worker.TaskError(worker.TRANSFER_ERROR)
            if self.lease.batch_failed.wait(2):
                finished.append(number)

        with self.assertRaisesRegex(worker.TaskError, worker.TRANSFER_ERROR):
            self.site.download_batch(self.lease, receive, enumerate(range(500)))
        self.assertEqual(sorted(finished), [1, 2, 3])
        self.assertFalse(self.lease.cancelled())

    def test_batch_invalid_last_file_prevents_all_network_reads(self):
        files = [{"id": str(i), "name": "safe.txt", "mime": "text/plain", "size": 1} for i in range(10)]
        files[-1]["name"] = "../bad.txt"
        batch = Mock()
        with self.assertRaises(worker.TaskError):
            worker.prepare([{"role": "user", "content": "", "files": files}], Path("."), Mock(),
                           self.lease.cancelled, demo=False, batch=batch)
        batch.assert_not_called()
