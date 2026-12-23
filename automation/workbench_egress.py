"""Per-job TLS transport for Windows LPAC clients without IP capabilities.

No login, system proxy, desktop HTTP stack, TLS termination or command execution.
Only the current Job Object may open this temporary AF_UNIX endpoint.
"""
from __future__ import annotations

from contextlib import contextmanager, suppress
import ctypes as c
from functools import lru_cache
from hashlib import sha256
import ipaddress
import os
from pathlib import Path
import re
import select
import socket
import ssl
import tempfile
import threading
import time


_MAX_CONNECTIONS = 8
_MAX_HEADER = 32768
_HEADER_WAIT = 10
_IDLE = 90
_PORT = 443
_AF_UNIX = 1  # supported by Winsock, not exposed as a constant by Windows CPython
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_SPECIAL = {"arpa", "home", "internal", "invalid", "lan", "local", "localhost", "onion", "test"}
# Limit outstanding DNS calls across all chats even if the system resolver stalls.
_LOOKUPS = threading.BoundedSemaphore(32)

# The Windows system curl uses SSPI, unavailable without opening additional
# identity services to the LPAC. Use the standalone upstream LibreSSL build.
_CURL = "curl-8.24.0_4-win64-mingw"
_ZIP_HASH = "0dde57adcdb805c3eb0a1200d944527c19c16bddc84c5465ce3efdad7b4e4064"
_EXE_HASH = "94518d74a32d9dd0254dfed9f1daa18b5868ff524994c57bef135b754fd0ecde"


def _binary():
    return Path(os.environ["LOCALAPPDATA"]) / "LeduWorkbench/runtime" / _CURL / "curl.exe"


@lru_cache(maxsize=1)
def curl():
    path = _binary()
    if path.resolve(strict=True) != path or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("unexpected curl installation")
    data = path.read_bytes()
    if sha256(data).hexdigest() != _EXE_HASH:
        raise ValueError("unexpected curl digest")
    return data


def _via_gateway(ip):
    # GetBestRoute returns a MIB_IPFORWARDROW. Require an indirect default
    # route. No host, directly attached subnet or specific intranet route.
    row = (c.c_uint32 * 14)()
    destination = c.c_uint32(int.from_bytes(ip.packed, "little"))
    result = c.windll.iphlpapi.GetBestRoute(destination, 0, c.byref(row))
    return result == 0 and row[0] == row[1] == 0 and row[3] != 0 and row[5] == 4


def _destinations(host):
    # Do not let getaddrinfo interpret integer, octal or shortened addresses.
    # IPv6 (including NAT64/transition routes) is intentionally unsupported.
    try:
        addresses = [ipaddress.IPv4Address(host)]
    except ipaddress.AddressValueError:
        labels = host.lower().split(".")
        if (len(host) > 253 or len(labels) < 2 or labels[-1] in _SPECIAL
                or not re.fullmatch("[a-z][a-z0-9-]{1,62}", labels[-1])
                or not all(map(_LABEL.fullmatch, labels))):
            raise PermissionError from None
        if not _LOOKUPS.acquire(blocking=False):
            raise OSError("resolver busy")
        try:
            # Absolute FQDN only. Reject mixed public/private A records.
            rows = socket.getaddrinfo(host + ".", _PORT, socket.AF_INET, socket.SOCK_STREAM)
        finally:
            _LOOKUPS.release()
        addresses = list(dict.fromkeys(ipaddress.IPv4Address(row[4][0]) for row in rows))
    if not addresses or any(not ip.is_global or ip.is_multicast or ip.is_reserved
                            or str(ip) == "168.63.129.16"  # Azure platform virtual IP
                            or not _via_gateway(ip) for ip in addresses):
        raise PermissionError
    return [str(ip) for ip in addresses]


def _read_target(client):
    # Have OpenSSL parse the ClientHello, without any certificate or TLS
    # response. Relay the original bytes unchanged to the pinned public peer.
    # Only the LPAC client and the public server establish a TLS session.
    names = []

    def inspect_name(_, name, context):
        if name:
            names.append(name)
        return ssl.ALERT_DESCRIPTION_ACCESS_DENIED

    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.sni_callback = inspect_name
    incoming = ssl.MemoryBIO()
    parser = context.wrap_bio(incoming, ssl.MemoryBIO(), server_side=True)
    deadline = time.monotonic() + _HEADER_WAIT
    header = bytearray()
    while not names:
        left = deadline - time.monotonic()
        if left <= 0 or len(header) >= _MAX_HEADER:
            raise PermissionError
        client.settimeout(left)
        part = client.recv(_MAX_HEADER - len(header))
        if not part:
            raise ConnectionError
        header.extend(part)
        incoming.write(part)
        try:
            parser.do_handshake()
        except ssl.SSLWantReadError:
            continue
        except ssl.SSLError:
            if not names:
                raise PermissionError from None
    return names[0], header


def _relay(client, remote, header, stop):
    # One idle timer for both directions. Keep at most one pending block
    # per direction and observe cancellation even on a full send buffer.
    client.setblocking(False)
    remote.setblocking(False)
    peers = {client: remote, remote: client}
    pending = {remote: header}
    last = time.monotonic()
    while (peers or pending) and not stop.is_set() and time.monotonic() - last < _IDLE:
        sources = [src for src, dst in peers.items() if dst not in pending]
        readable, writable, _ = select.select(sources, list(pending), [], 0.5)
        for dst in writable:
            block = pending[dst]
            try:
                sent = dst.send(block)
            except BlockingIOError:
                continue
            if not sent:
                return
            last = time.monotonic()
            if sent == len(block):
                del pending[dst]
            else:
                pending[dst] = block[sent:]
        for src in readable:
            try:
                block = src.recv(65536)
            except BlockingIOError:
                continue
            if block:
                pending[peers[src]] = block
                last = time.monotonic()
            else:
                peers.pop(src).shutdown(socket.SHUT_WR)


def _serve(client, stop):
    name, header = _read_target(client)
    if stop.is_set():
        return
    addresses = _destinations(name)
    for address in addresses[:4]:
        if stop.is_set():
            return
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as remote:
            remote.settimeout(8)
            try:
                # Numeric address only. No redirect, second lookup or proxy.
                remote.connect((address, _PORT))
            except OSError:
                continue
            if stop.is_set() or remote.getpeername() != (address, _PORT):
                return
            _relay(client, remote, header, stop)
            return


def _same_job(ws, handle, job):
    import win32api
    import win32job
    import pywintypes

    # SIO_AF_UNIX_GETPEERPID (afunix.h). Reject even local desktop clients.
    pid, size = c.c_ulong(), c.c_ulong()
    if ws.WSAIoctl(c.c_size_t(handle), 0x58000100, None, 0, c.byref(pid), 4,
                   c.byref(size), None, None) or not pid.value:
        return False
    try:
        process = win32api.OpenProcess(0x1000, False, pid.value)
        try:
            return win32job.IsProcessInJob(process, job)
        finally:
            process.Close()
    except pywintypes.error:
        return False


@contextmanager
def endpoint(principal, job):
    import win32security as sec
    ws = c.WinDLL("ws2_32")
    ws.accept.restype = c.c_size_t
    with tempfile.TemporaryDirectory(prefix="le-") as folder, socket.socket(_AF_UNIX, 1) as listener:
        directory = Path(folder).resolve(strict=True)
        path = directory / "s"
        name = str(path).encode("utf8")
        if len(name) >= 108:
            raise ValueError("AF_UNIX path too long")
        # Windows checks FILE_WRITE_DATA on the socket. No directory, delete
        # or ACL rights. The SID disappears with this one LPAC.
        args = str(directory), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION
        acl = sec.GetNamedSecurityInfo(*args).GetSecurityDescriptorDacl()
        acl.AddAccessAllowedAceEx(sec.ACL_REVISION, 9, 2, principal)  # object inherit, inherit only
        sec.SetNamedSecurityInfo(*args, None, None, acl, None)
        addr = c.create_string_buffer(b"\x01\x00" + name, 110)
        fd = c.c_size_t(listener.fileno())
        if ws.bind(fd, addr, c.sizeof(addr)):
            raise c.WinError(ws.WSAGetLastError())
        listener.listen(_MAX_CONNECTIONS)
        listener.setblocking(False)
        stop = threading.Event()
        lock = threading.Lock()
        active = set()

        def handle(client):
            try:
                with client, suppress(OSError, ValueError):
                    _serve(client, stop)
            finally:
                with lock:
                    active.discard(client)

        def accept():
            while not stop.is_set():
                if not select.select([listener], [], [], 0.2)[0]:
                    continue
                raw = ws.accept(fd, None, None)
                if raw == c.c_size_t(-1).value:
                    continue
                client = socket.socket(_AF_UNIX, socket.SOCK_STREAM, fileno=raw)
                with lock:
                    if len(active) >= _MAX_CONNECTIONS or not _same_job(ws, raw, job):
                        client.close()
                        continue
                    active.add(client)
                threading.Thread(target=handle, args=(client,), daemon=True).start()

        service = threading.Thread(target=accept, daemon=True)
        service.start()
        try:
            yield path
        finally:
            stop.set()
            service.join()
            with lock:
                for client in active:
                    with suppress(OSError):
                        client.shutdown(socket.SHUT_RDWR)


if __name__ == "__main__":
    import io
    import sys
    from zipfile import ZipFile

    data = Path(sys.argv[1]).read_bytes()
    if sha256(data).hexdigest() != _ZIP_HASH:
        raise ValueError("unexpected curl archive")
    with ZipFile(io.BytesIO(data)) as archive:
        binary = archive.read(_CURL + "/bin/curl.exe")
    if sha256(binary).hexdigest() != _EXE_HASH:
        raise ValueError("unexpected curl executable")
    destination = _binary()
    destination.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    if destination.parent.resolve(strict=True) != destination.parent:
        raise ValueError("linked installation")
    if not destination.exists():
        with destination.open("xb") as stream:
            stream.write(binary)
    curl()
