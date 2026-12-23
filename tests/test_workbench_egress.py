"""Offline boundary tests. Public HTTPS is opt-in in native_wallclock.mjs."""
import ctypes as c
import ipaddress
import os
from pathlib import Path
import socket
import ssl
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from automation import workbench_egress as net
from automation.workbench_container import container
from tests import test_workbench_container as boundary


def hello(host):
    output = ssl.MemoryBIO()
    session = ssl.create_default_context().wrap_bio(ssl.MemoryBIO(), output, server_hostname=host)
    try:
        session.do_handshake()
    except ssl.SSLWantReadError:
        return output.read()
    raise AssertionError("expected a pending ClientHello")


class PublicDestinationTests(unittest.TestCase):
    def test_non_public_and_ambiguous_names_never_connect(self):
        with patch.object(net.socket, "getaddrinfo") as lookup, patch.object(net, "_via_gateway") as route:
            for host in ("127.0.0.1", "127.1", "2130706433", "0177.0.0.1", "0x7f000001",
                         "0.0.0.0", "10.0.0.4", "192.168.22.10", "172.16.0.1", "169.254.169.254",
                         "168.63.129.16", "100.100.100.200", "198.18.1.1", "192.0.2.1", "224.0.0.1",
                         "::1", "::ffff:127.0.0.1", "64:ff9b::a00:1", "localhost", "a.localhost",
                         "host.local", "metadata.google.internal", "invalid..example", "a/b.example",
                         "a:b.example", "a@example.org", "example.org:444", "a.example.org."):
                with self.subTest(host=host), self.assertRaises(PermissionError):
                    net._destinations(host)
            lookup.assert_not_called()
            route.assert_not_called()

    def test_mixed_dns_routes_and_pinned_peer(self):
        def row(address):
            return socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443)

        rows = [row("1.1.1.1"), row("10.0.0.1")]
        with patch.object(net.socket, "getaddrinfo", return_value=rows) as lookup, \
                patch.object(net, "_via_gateway", return_value=True) as route:
            with self.assertRaises(PermissionError):
                net._destinations("example.org")
            rows.pop()
            route.return_value = False
            with self.assertRaises(PermissionError):
                net._destinations("example.org")
            route.return_value = True
            lookup.reset_mock()
            client = Mock()
            packet = hello("example.org")
            client.recv.side_effect = [packet[:50], packet[50:]]
            with patch.object(socket, "socket") as factory, patch.object(net, "_relay") as relay:
                remote = factory.return_value.__enter__.return_value
                remote.getpeername.return_value = ("1.1.1.1", 443)
                stop = threading.Event()
                net._serve(client, stop)
                lookup.assert_called_once_with("example.org.", 443, socket.AF_INET, socket.SOCK_STREAM)
                remote.connect.assert_called_once_with(("1.1.1.1", 443))
                relay.assert_called_once_with(client, remote, packet, stop)

    def test_no_plaintext_no_missing_sni_no_dial_after_cancel(self):
        with patch.object(net, "_destinations") as resolve:
            for packet in (b"GET / HTTP/1.1\r\n\r\n", hello(None)):
                client = Mock()
                client.recv.side_effect = [packet, b""]
                with self.assertRaises(OSError):
                    net._serve(client, threading.Event())
            client = Mock()
            client.recv.return_value = hello("example.org")
            stop = threading.Event()
            stop.set()
            net._serve(client, stop)
            resolve.assert_not_called()

    def test_large_one_way_transfer_and_stop_close_promptly(self):
        from contextlib import ExitStack
        with ExitStack() as stack:
            client, sender, remote, reader = [stack.enter_context(s) for s in (*socket.socketpair(), *socket.socketpair())]
            reader.settimeout(3)
            sender.settimeout(3)
            stop = threading.Event()
            worker = threading.Thread(target=net._relay, args=(client, remote, b"begin", stop), daemon=True)
            worker.start()
            try:
                self.assertEqual(reader.recv(5), b"begin")
                for _ in range(20):
                    block = os.urandom(65536)
                    reader.sendall(block)
                    data = bytearray()
                    while len(data) < len(block):
                        part = sender.recv(len(block) - len(data))
                        self.assertTrue(part)
                        data.extend(part)
                    self.assertEqual(data, block)
            finally:
                stop.set()
                worker.join(2)
            self.assertFalse(worker.is_alive())

    def test_corrupt_executable_is_not_loaded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve() / "curl.exe"
            path.write_bytes(b"tampered")
            with patch.object(net, "_binary", return_value=path), self.assertRaises(ValueError):
                net.curl.__wrapped__()


@unittest.skipUnless(os.name == "nt", "requires Windows LPAC and registered CLI")
class IsolatedSocketTests(unittest.TestCase):
    def test_windows_route_must_be_indirect_and_default(self):
        for dest, mask, gateway, kind, accepted in (
            (0, 0, 1, 4, True), (1, 255, 1, 4, False), (0, 0, 0, 3, False),
            (0, 0, 1, 3, False), (0, 0, 0, 4, False)
        ):
            def route(ip, local, pointer):
                row = pointer._obj
                row[0], row[1], row[3], row[5] = dest, mask, gateway, kind
                return 0
            with patch.object(c.windll.iphlpapi, "GetBestRoute", route):
                self.assertEqual(net._via_gateway(ipaddress.IPv4Address("1.1.1.1")), accepted)

    def test_task_sid_and_process_group_are_both_required(self):
        # Synthetic paths only. No credentials, teacher sessions or external traffic.
        from automation.workbench_desktop import installed_cli
        cli = installed_cli()
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp).resolve()
            a, b = parent / "one", parent / "two"
            a.mkdir()
            b.mkdir()
            with container(cli, a) as first, container(cli, b) as second:
                endpoint = first.env["LEDU_HTTPS_SOCKET"]
                self.assertNotEqual(endpoint, second.env["LEDU_HTTPS_SOCKET"])
                # The host has directory access, but belongs to the wrong job.
                with socket.socket(1, 1) as peer:
                    addr = c.create_string_buffer(b"\x01\x00" + endpoint.encode(), 110)
                    self.assertEqual(c.windll.ws2_32.connect(c.c_size_t(peer.fileno()), addr, 110), 0)
                    peer.settimeout(3)
                    try:
                        self.assertEqual(peer.recv(1), b"")
                    except ConnectionResetError:
                        pass
                (b / "boundary.py").write_text(f"""
import ctypes as c
import os, socket, ssl
from pathlib import Path
assert 'WORKBENCH_WORKER_KEY' not in os.environ
assert Path(os.environ['USERPROFILE']) == Path.cwd()/'.runtime'
assert Path(os.environ['CODEX_HOME']) == Path.cwd()/'.runtime'
with socket.socket(1, 1) as peer:
    addr = c.create_string_buffer(b'\\x01\\x00' + {endpoint!r}.encode(), 110)
    assert c.windll.ws2_32.connect(c.c_size_t(peer.fileno()), addr, 110) == -1
    assert c.windll.ws2_32.WSAGetLastError() == 10013
for family in (socket.AF_INET, socket.AF_INET6):
    try:
        socket.socket(family)
    except PermissionError as e:
        assert e.winerror == 10013
    else:
        raise AssertionError('raw IP available')
try:
    with socket.create_connection(('host.local', 443),timeout=3) as sock:
        ssl.create_default_context().wrap_socket(sock,server_hostname='host.local')
except OSError:
    pass
else:
    raise AssertionError('local TLS available')
""", encoding="utf8")
                with patch.object(net.socket, "getaddrinfo", side_effect=AssertionError) as lookup:
                    boundary.WindowsExecutor._run(self, second, "python boundary.py", b)
                    lookup.assert_not_called()
            self.assertFalse(Path(endpoint).exists())
