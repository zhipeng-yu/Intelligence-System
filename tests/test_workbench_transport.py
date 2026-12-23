"""Synthetic desktop transport. The socket boundary is stubbed before any network I/O."""
import io
import secrets
import ssl
import threading
import unittest
import uuid
from unittest.mock import Mock, patch

from automation import workbench_worker as worker
from automation.workbench_desktop import ORIGIN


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
        self.registry = self.enterContext(patch.object(worker.urllib.request, "getproxies_registry",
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

    def test_healthy_slow_download_can_exceed_five_minutes_but_not_job_limit(self):
        item = {"id": "synthetic", "size": 11 * 1024 * 1024}
        start = self.lease.started
        with patch.object(worker.time, "monotonic", return_value=start) as clock:
            def receive(*args, transfer, **kwargs):
                check = transfer[-1]
                clock.return_value = self.lease.renewed = start + 720
                self.assertFalse(check())
                clock.return_value = self.lease.renewed = start + 28 * 60
                check()

            self.site.request = receive
            with self.assertRaisesRegex(worker.TaskError, worker.TRANSFER_ERROR):
                self.site.download(self.lease, item, io.BytesIO())
