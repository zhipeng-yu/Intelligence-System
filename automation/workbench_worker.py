"""Lease-bound workbench consumer with isolated loopback, desktop and managed modes."""
from __future__ import annotations

import argparse
import contextlib
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from functools import partial
import hashlib
import http.client
from itertools import count
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import secrets
import select
import shutil
import socket
import ssl
import stat
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .workbench_execution import (
    OUTPUT_ERROR, Cancelled, Codex, Demo, ExecutorOffline, IsolatedHost, TaskError,
    collect, prepare, resolve_options,
)
from .workbench_network import desktop_proxy as _desktop_proxy
from .workbench_usage import Usage


BASE = "/api/workbench/worker/"
HEARTBEAT = 5
MODEL_REFRESH = 30 * 60
MODEL_RETRY = 60
RENEW = 20
LEASE_MARGIN = 75
REQUEST_TIMEOUT = 12
CONNECT_TIMEOUT = 3
ADDRESS_DELAY = 0.15
DNS_TTL = 60
KEEP_ALIVE = 40
POLL_ACTIVE = 0.5
POLL_IDLE = 1.5
ACTIVE_SECONDS = 60
MAX_PARALLEL = 8
PROGRESS_INTERVAL = 0.55
STAGES = {"正在处理", "正在接收附件", "正在恢复传输", "正在阅读附件", "正在查找资料", "正在生成图片", "正在制作文件",
          "正在检查成品", "正在计算", "正在核对", "正在回答"}
SMALL_BYTES = 50 * 1024 * 1024
READ_BUFFER = 256 * 1024
UPLOAD_BUFFER = 128 * 1024
DOWNLOAD_SECONDS = 300
DOWNLOAD_MIN_RATE = 12 * 1024
DOWNLOAD_STALLS = 6
DOWNLOAD_BACKOFF = 0.3
TRANSFER_ERROR = "附件传输未完成，已停止本次处理。请稍后重新发送。"
RESULT_REJECTED = "本次结果未通过网站校验，未能交付。"
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
INTERRUPTED = "本机处理已中断，本轮结果未确认。请先查看记录和已执行的操作，避免重复提交。"
_SEQUENCE = count(1)
_LOG = logging.Logger("workbench", level=logging.INFO)
_LOG.propagate = False


def enable_diagnostics(folder):
    """Desktop-only bounded telemetry. Never attach stderr, payloads or exceptions."""
    try:
        if not folder.is_dir() or folder.resolve() != folder:
            return
        path = folder / "worker-events.log"
        for file in (path, path.with_suffix(".log.1")):
            if file.resolve() != file or (file.exists() and
                                          (not file.is_file() or file.stat().st_nlink != 1)):
                return
        handler = RotatingFileHandler(path, maxBytes=256 * 1024, backupCount=1, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        _LOG.addHandler(handler)
    except (OSError, RuntimeError):
        pass


def _receive(response, item, target, offset, cancelled, *, recover=None):
    size = item["size"]
    if response.status == 206:
        if (not offset or response.getheader("Content-Range") != f"bytes {offset}-{size - 1}/{size}"):
            raise TaskError(TRANSFER_ERROR)
    elif response.status == 200:
        # An older deployment can ignore Range. Never append a full response.
        offset = 0
    else:
        raise TaskError(TRANSFER_ERROR)
    remaining = size - offset
    encoding = response.headers.get("Content-Encoding")
    if (response.getheader("Content-Length") not in (str(remaining), None)
            or response.headers.get_content_type() != item["mime"]
            or isinstance(encoding, str) and encoding.lower() != "identity"):
        raise TaskError(TRANSFER_ERROR)
    try:
        target.seek(offset)
        target.truncate()
    except OSError:
        raise TaskError("本机无法暂存附件，请释放磁盘空间后重试。") from None
    # read1 preserves each received prefix before a timeout, instead of losing
    # all bytes buffered inside a still-incomplete 256 KiB read.
    read = response.read1 if hasattr(type(response), "read1") else response.read
    started = time.monotonic()
    next_probe = started + 3
    baseline = remaining
    while remaining:
        if cancelled():
            raise Cancelled
        chunk = read(min(remaining, READ_BUFFER))
        if not chunk:
            raise Unavailable
        if len(chunk) > remaining:
            raise TaskError(TRANSFER_ERROR)
        try:
            written = target.write(chunk)
            if written is not None and written != len(chunk):
                raise OSError
        except OSError:
            raise TaskError("本机无法暂存附件，请释放磁盘空间后重试。") from None
        remaining -= len(chunk)
        # Small attachments can stall for minutes too. Check a moving window
        # so a fast first chunk cannot hide a later slowdown. Keep the direct
        # GET alive unless the replacement has already passed TLS checks.
        if recover and remaining >= 32 * 1024 and (now := time.monotonic()) >= next_probe:
            if baseline - remaining < (now - started) * 128 * 1024:
                tunnel = recover()
                if tunnel:
                    raise _ResumeTunnel(tunnel)
                next_probe = now + 12
            else:
                next_probe = now + 3
            started, baseline = now, remaining
    if response.read(1):
        raise TaskError(TRANSFER_ERROR)


class Unavailable(Exception):
    """Transport outcome unknown. Never retry a model call."""


class _ResumeTunnel(Unavailable):
    def __init__(self, tunnel):
        self.tunnel = tunnel


class Rejected(Exception):
    def __init__(self, status):
        self.status = status


def multipart(ticket, status, content, files, upload_ids=()):
    boundary = secrets.token_hex(24)
    parts = []
    fields = {**ticket, "status": status, "content": content}
    if upload_ids:
        fields["upload_ids"] = json.dumps(upload_ids, separators=(",", ":"))
    for field, value in fields.items():
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n'
                      f'{value}\r\n').encode("utf-8"))
    if len(files) > 5 or sum(f.size for f in files) > SMALL_BYTES:
        raise TaskError(OUTPUT_ERROR)
    for path, mime, size in files:
        with path.open("rb") as source:
            data = source.read(size + 1)
        if len(data) != size:
            raise TaskError(OUTPUT_ERROR)
        parts.extend([(f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
                       f'filename="{path.name}"\r\nContent-Type: {mime}\r\n\r\n').encode("utf-8"),
                      data, b"\r\n"])
    parts.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(parts), {"Content-Type": "multipart/form-data; boundary=" + boundary}


class _SecureOrigin:
    """One verified HTTPS origin. Race connection setup only, never HTTP requests."""

    def __init__(self, host, port):
        self.host, self.port = host, port or 443
        self.context = ssl.create_default_context()
        self.context.set_alpn_protocols(["http/1.1"])
        self.lock = threading.Lock()
        self.addresses = []
        self.expires = 0
        self.resolving = None

    def _lookup(self, done):
        addresses = []
        try:
            # Interleave IPv4 and IPv6 so one unavailable family cannot consume
            # the entire connection budget. Retain the OS resolver's first choice.
            infos = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
            choices = list(dict.fromkeys((family, addr) for family, _, _, _, addr in infos
                                         if family in (socket.AF_INET, socket.AF_INET6)))
            while choices and len(addresses) < 8:
                index = next((i for i, row in enumerate(choices)
                              if addresses and row[0] != addresses[-1][0]), 0)
                addresses.append(choices.pop(index))
        except OSError:
            pass
        finally:
            with self.lock:
                self.addresses = addresses
                self.expires = time.monotonic() + DNS_TTL if addresses else 0
                self.resolving = None
                done.set()

    def _resolve(self, deadline):
        with self.lock:
            if time.monotonic() < self.expires:
                return self.addresses
            if self.resolving is None:
                self.resolving = threading.Event()
                threading.Thread(target=self._lookup, args=(self.resolving,), daemon=True).start()
            ready = self.resolving
        if not ready.wait(max(0, deadline - time.monotonic())):
            raise Unavailable
        with self.lock:
            return self.addresses

    def _dial(self, address, deadline):
        family, addr = address
        with socket.socket(family, socket.SOCK_STREAM) as tcp:
            tcp.settimeout(max(0, deadline - time.monotonic()))
            tcp.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            tcp.connect(addr)
            tcp.settimeout(max(0, deadline - time.monotonic()))
            # Verification and SNI always use the site name, never a cached IP.
            return self.context.wrap_socket(tcp, server_hostname=self.host)

    def connect(self, timeout):
        deadline = time.monotonic() + min(CONNECT_TIMEOUT, timeout)
        addresses = self._resolve(deadline)
        ready = threading.Condition()
        winner = None
        pending = 0
        finished = False

        def attempt(address):
            nonlocal winner, pending
            sock = None
            try:
                sock = self._dial(address, deadline)
            except (OSError, ValueError):
                pass
            finally:
                with ready:
                    pending -= 1
                    if sock is not None:
                        if winner is None and not finished:
                            winner = (address, sock)
                        else:
                            sock.close()
                    ready.notify()

        index, launch = 0, 0
        with ready:
            try:
                while winner is None:
                    now = time.monotonic()
                    if now >= deadline or (not pending and index == len(addresses)):
                        break
                    if index < len(addresses) and (not pending or now >= launch):
                        pending += 1
                        threading.Thread(target=attempt, args=(addresses[index],), daemon=True).start()
                        index += 1
                        launch = now + ADDRESS_DELAY
                    wake = min(deadline, launch) if index < len(addresses) else deadline
                    ready.wait(max(0, wake - time.monotonic()))
            finally:
                finished = True
        with self.lock:
            if self.addresses is addresses:
                if winner:
                    self.addresses = sorted(addresses, key=lambda a: a != winner[0])
                else:
                    self.expires = 0
        if not winner:
            raise Unavailable
        winner[1].settimeout(timeout)
        return winner[1]


class Site:
    def __init__(self, base_url, key, demo, *, desktop=False):
        if desktop:
            from .workbench_desktop import ORIGIN
            if demo or base_url not in (ORIGIN, ORIGIN + "/") or os.name != "nt":
                raise ValueError
        url = urlsplit(base_url)
        if (url.username is not None or not url.hostname or url.path not in ("", "/")
                or url.query or url.fragment or not re.fullmatch(r"[!-~]{32,512}", key)):
            raise ValueError
        if demo:
            if url.scheme != "http" or url.hostname not in {"localhost", "127.0.0.1", "::1"} or not url.port:
                raise ValueError
        elif url.scheme != "https":
            raise ValueError
        self.host = "127.0.0.1" if url.hostname == "localhost" else url.hostname
        self.port = url.port
        self.key = key
        self.demo = demo
        self.desktop = desktop
        self.max_parallel = self.parallel = 1
        self.receivers = ThreadPoolExecutor(max_workers=8, thread_name_prefix="attachments")
        self.proxy_retry = 0
        self.connection = http.client.HTTPConnection if demo else http.client.HTTPSConnection
        self.origin = None if demo else _SecureOrigin(self.host, self.port)
        self.pool = []
        self.pool_lock = threading.Lock()
        self.office = None
        self.closed = False

    def _tunnel(self, proxy, budget):
        # Socket timeouts alone cannot bound a trickle of CONNECT headers.
        # Only this short-lived dialer can see a late socket. It never receives
        # the HTTP request, and closes the socket if the caller has moved on.
        ready = threading.Condition()
        finished = False
        result = None
        tunnel = self.connection(*proxy, timeout=budget, context=self.origin.context)
        tunnel.set_tunnel(self.host, 443)

        def dial():
            nonlocal finished, result
            verified = False
            try:
                # CONNECT carries only the public authority. HTTPSConnection uses
                # the tunnel destination for SNI, certificate checks and Host.
                tunnel.connect()
                verified = True
            except (http.client.HTTPException, OSError, ValueError):
                pass
            finally:
                with ready:
                    if verified and not finished:
                        result = tunnel
                    else:
                        tunnel.close()
                    finished = True
                    ready.notify()

        with ready:
            threading.Thread(target=dial, daemon=True).start()
            if not ready.wait_for(lambda: finished, budget):
                finished = True
                return None
            return result

    def _borrow(self, timeout, *, file_transfer=False):
        # An active request owns its connection exclusively. A slow upload or
        # progress call never holds the lock or delays a renewal or final answer.
        proxy = _desktop_proxy() if self.desktop else None
        cooling = proxy and not file_transfer and time.monotonic() < self.proxy_retry
        while True:
            with self.pool_lock:
                if self.closed:
                    raise Unavailable
                if not self.pool:
                    break
                since, conn = self.pool.pop()
            try:
                sock = conn.sock
                # A temporary direct fallback must not stay hot forever after
                # the local route recovers. Also honor Windows setting changes.
                if (time.monotonic() - since < KEEP_ALIVE and sock is not None
                        and (not self.desktop or (conn.host, conn.port) == proxy
                             or (conn.host == self.host and (not proxy or cooling)))
                        and not any(select.select([sock], [], [sock], 0))):
                    sock.settimeout(timeout)
                    conn.timeout = timeout
                    return conn
            except (OSError, ValueError):
                pass
            conn.close()
        if self.origin is None:
            return self.connection(self.host, self.port, timeout=timeout)
        budget = min(CONNECT_TIMEOUT, timeout)
        if proxy and not cooling:
            deadline = time.monotonic() + budget
            # File transfers may use the full connect interval. Keep short
            # heartbeat/lease deadlines independent of this extra allowance.
            tunnel = self._tunnel(proxy, budget if file_transfer else budget / 2)
            if tunnel:
                self.proxy_retry = 0
                tunnel.sock.settimeout(timeout)
                tunnel.timeout = timeout
                return tunnel
            self.proxy_retry = time.monotonic() + HEARTBEAT
            if not file_transfer:
                budget = deadline - time.monotonic()
            if budget <= 0:
                raise Unavailable
        conn = self.connection(self.host, self.port, timeout=timeout, context=self.origin.context)
        conn.sock = self.origin.connect(budget)
        conn.sock.settimeout(timeout)
        return conn

    def _release(self, conn):
        with self.pool_lock:
            if not self.closed and len(self.pool) < 6:
                self.pool.append((time.monotonic(), conn))
                return
        conn.close()

    def close(self):
        with self.pool_lock:
            self.closed = True
            idle, self.pool = self.pool, []
        for _, conn in idle:
            conn.close()
        if self.receivers:
            self.receivers.shutdown(cancel_futures=True)

    def download_batch(self, lease, receive, pairs):
        # Limit a single chat to four reads and all multi-file batches to
        # eight. Single attachments and lease renewals never join this pool.
        pending = set()
        try:
            while True:
                if lease.cancelled():
                    raise Cancelled
                while len(pending) < 4:
                    pair = next(pairs, None)
                    if pair is None:
                        break
                    pending.add(self.receivers.submit(receive, *pair))
                if not pending:
                    return
                done, pending = wait(pending, timeout=0.2, return_when=FIRST_COMPLETED)
                for future in done:
                    future.result()
        except BaseException:
            # Keep the lease alive to return the original failure. Close all
            # sibling files before the task directory can be removed.
            lease.batch_failed.set()
            wait([future for future in pending if not future.cancel()])
            raise

    def _recover_tunnel(self):
        proxy = _desktop_proxy()
        if not proxy:
            return False
        tunnel = self._tunnel(proxy, CONNECT_TIMEOUT / 2)
        if tunnel:
            self.proxy_retry = 0
        return tunnel

    def request(self, action, body, headers, *, method="POST", transfer=None):
        # Route selection ends before request(). Never redirect or replay a write here.
        timeout = 3 if action in ("heartbeat", "renew", "progress", "question", "live-progress", "signals",
                                  "viewed-images") else REQUEST_TIMEOUT
        conn = response = None
        reusable = False
        try:
            conn = self._borrow(timeout, file_transfer=transfer is not None or method == "PUT" or action == "result")
            conn.request(method, BASE + action, body,
                         {**headers, "X-Workbench-Key": self.key})
            response = conn.getresponse()
            if response.status == 429 or response.status >= 500:
                raise Unavailable
            if not 200 <= response.status < 300:
                raise Rejected(response.status)
            if transfer:
                direct = self.desktop and conn.host == self.host and method == "GET"
                try:
                    _receive(response, *transfer, recover=self._recover_tunnel if direct and _desktop_proxy() else None)
                except _ResumeTunnel as switch:
                    # Reserve the new socket for this exact read. Never let a
                    # concurrent heartbeat take it or replay a submitted write.
                    old, conn = conn, switch.tunnel
                    old.close()
                    response.close()
                    item, target, _, cancelled = transfer
                    if cancelled():
                        raise Cancelled
                    offset = target.tell()
                    conn.sock.settimeout(timeout)
                    conn.request("GET", BASE + action, headers={**headers, "Range": f"bytes={offset}-",
                                                               "X-Workbench-Key": self.key})
                    response = conn.getresponse()
                    if response.status == 429 or response.status >= 500:
                        raise Unavailable
                    if response.status not in (200, 206):
                        raise Rejected(response.status)
                    _receive(response, item, target, offset, cancelled)
                reusable = True
                return
            # History can contain multi-part final answers and all confirmed inputs.
            limit = None if action in ("claim", "history") else 1024 * 1024
            data = response.read() if limit is None else response.read(limit + 1)
            if (limit and len(data) > limit) or (isinstance(response.length, int) and response.length):
                raise Unavailable
            reply = json.loads(data)
            if not isinstance(reply, dict) or (action not in ("claim", "uploads") and reply.get("ok") is not True):
                raise Unavailable
            reusable = True
            return reply
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise Unavailable from exc
        finally:
            if response is not None:
                response.close()
            if reusable and response.will_close is False and conn.sock is not None:
                self._release(conn)
            elif conn is not None:
                conn.close()

    def post(self, action, payload):
        return self.request(action, json.dumps(payload, ensure_ascii=False).encode(), {"Content-Type": "application/json"})

    def heartbeat(self, ready, catalog=None):
        data = {"ready": ready, "demo": self.demo}
        if ready:
            if getattr(self, "branch", False):
                data["branch"] = True
            if self.desktop or self.demo:
                data["metered"] = True
                data["points"] = True
            data["catalog"] = catalog or []
            # Older Pages validates parallel before ignoring unknown fields.
            data["parallel"] = min(self.max_parallel, 4)
            if self.max_parallel > 4:
                data["max_parallel"] = self.max_parallel
        if self.office is not None and ready:
            data["office"] = True
        reply = self.post("heartbeat", data)
        if self.office is not None and reply.get("preview"):
            self.office.set()
        if ready:
            # Request eight only after Pages confirms it. Rollbacks to four
            # or legacy two-slot deployments take effect on the next heartbeat.
            offered = reply.get("parallel", 2)
            self.parallel = min(self.max_parallel, offered) if type(offered) is int and offered in (1, 2, 4, 8) else 1

    def download(self, lease, item, target):
        if not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", item["id"]):
            raise TaskError(TRANSFER_ERROR)
        # Check actual progress per file, even when history is requested
        # late in a turn. A healthy large download can span many windows.
        duration = max(DOWNLOAD_SECONDS, min(1200, item["size"] / DOWNLOAD_MIN_RATE))
        deadline = time.monotonic() + duration
        offset = high_water = stalls = checkpoint = 0

        def cancelled():
            nonlocal deadline, checkpoint
            if getattr(lease, "activity", None):
                lease.activity.check()
            if lease.cancelled() or lease.batch_failed.is_set():
                return True
            now = time.monotonic()
            if now >= deadline:
                received = target.tell()
                if received - checkpoint < duration * DOWNLOAD_MIN_RATE:
                    raise TaskError(TRANSFER_ERROR)
                deadline, checkpoint = now + duration, received
            return False

        for attempt in range(1, 33):
            if cancelled():
                raise Cancelled
            headers = {**lease.headers, "Accept-Encoding": "identity"}
            if offset:
                headers["Range"] = f"bytes={offset}-"
            try:
                self.request("office/source" if getattr(lease, "office", False) else "files/" + item["id"], None, headers, method="GET",
                             transfer=(item, target, offset, cancelled))
                if attempt > 1:
                    lease.event("download-resumed", attempt=attempt)
                return
            except Rejected as error:
                lease.event("download-rejected", status=error.status)
                if error.status in (401, 403, 409):
                    raise
                raise TaskError(TRANSFER_ERROR) from None
            except Unavailable as error:
                offset = target.tell()
                if not 0 <= offset < item["size"]:
                    raise TaskError(TRANSFER_ERROR) from None
                stalls = 0 if offset > high_water else stalls + 1
                high_water = max(offset, high_water)
                lease.event("download-timeout" if isinstance(error.__cause__, TimeoutError) else "download-retry",
                            attempt=attempt, percent=offset * 100 // item["size"])
                if lease.progress:
                    lease.progress("", "正在恢复传输")
                if stalls >= DOWNLOAD_STALLS:
                    break
                delay = 0 if stalls == 0 else min(5, DOWNLOAD_BACKOFF * 2 ** stalls)
                resume = min(deadline, time.monotonic() + delay)
                while not cancelled() and (left := resume - time.monotonic()) > 0:
                    lease.lost.wait(min(left, 0.2))
        raise TaskError(TRANSFER_ERROR)


class Lease:
    def __init__(self, job, stop):
        self.ticket = {field: job[field] for field in ("id", "lease")}
        if (not UUID.fullmatch(self.ticket["id"])
                or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", self.ticket["lease"])):
            raise ValueError
        self.headers = {"X-Job-Id": self.ticket["id"], "X-Job-Lease": self.ticket["lease"]}
        self.stop = stop
        self.started = self.renewed = time.monotonic()
        self.renew_lock = threading.Lock()
        self.progress = None
        self.activity = None
        self.usage = Usage(job.get("model"), job.get("point_rates"))
        self.points = bool(job.get("point_rates"))
        self.sequence = next(_SEQUENCE)
        self.lost = threading.Event()
        self.batch_failed = threading.Event()
        self.sources = {}
        self.issues = None

    def result_fields(self):
        # Publish the same projected activity and usage on delivery retries.
        fields = {**self.ticket, "usage": json.dumps(self.usage.snapshot(), separators=(",", ":"))}
        if self.sources:
            fields["sources"] = json.dumps(self.sources, separators=(",", ":"))
        if self.issues is not None:
            fields["partial"] = "1"
            if self.activity and self.issues:
                reasons = {"link":"链接目标不可用", "source":"来源未找到", "citation":"引用未能定位",
                           "file":"文件不可用或格式不受支持", "image":"图像未能保存", "copy":"成品复制失败",
                           "upload":"网站未接收文件", "validation":"文件内容校验未通过"}
                for n, issue in enumerate(self.issues, 1):
                    code, _, name = issue.partition(":")
                    label = name or f"第 {n} 项"
                    self.activity.note(f"{label} · {reasons.get(code, '未能交付')}", "failed", f"issue-{n}")
        if self.activity:
            fields.update(activity=self.activity.snapshot(final=True), ack=json.dumps(self.activity.receipts()),
                          answer_ack=json.dumps(self.activity.answer_receipts()))
        return fields

    def event(self, phase, *, attempt=0, percent=0, status=0):
        # Sequence is local to this process, unrelated to any website identity.
        # Callers pass only fixed labels and numeric operational counters.
        if _LOG.handlers:
            with contextlib.suppress(Exception):
                _LOG.info("task=%d phase=%s elapsed_ms=%d attempt=%d percent=%d status=%d", self.sequence,
                          phase, (time.monotonic() - self.started) * 1000, attempt, percent, status)

    def cancelled(self):
        now = time.monotonic()
        return self.stop.is_set() or self.lost.is_set() or now - self.renewed >= LEASE_MARGIN

    def retry(self, request):
        delay = 1
        deadline = time.monotonic() + 90
        while not self.cancelled() and time.monotonic() < deadline:
            try:
                return request()
            except Unavailable:
                resume = min(deadline, time.monotonic() + delay)
                while not self.cancelled() and (remaining := resume - time.monotonic()) > 0:
                    self.lost.wait(min(remaining, 0.2))
                delay = min(5, delay * 2)
        raise Cancelled

    def renew(self, site):
        if self.cancelled():
            raise Cancelled
        started = time.monotonic()
        usage = self.usage.snapshot()
        payload = {**self.ticket, "points": True} if self.points else self.ticket
        reply = site.post("renew", {**payload, "usage": usage} if usage["tokens"] else payload)
        if self.points and (not isinstance(reply, dict) or type(reply.get("point_budget")) is not int
                            or not 0 <= reply["point_budget"] <= 200_000_000_000):
            raise Unavailable
        # A delayed heartbeat must not overwrite a newer budget obtained
        # just before answering a question. Never hold the lock across I/O.
        with self.renew_lock:
            if self.cancelled():
                raise Cancelled
            if started >= self.renewed:
                if isinstance(reply, dict):
                    self.usage.budget(reply.get("point_budget" if self.points else "token_budget"), started)
                self.renewed = started


class Progress:
    """One latest public snapshot per lease, never a queue of text fragments."""

    buffered_answers = True

    def __init__(self, site, lease):
        self.site, self.lease = site, lease
        self.activity = lease.activity
        self.changed = threading.Event()
        self.expedite = threading.Event()
        self.closed = threading.Event()
        self.snapshot = None
        self.first_text = self.first_public = False
        self.lock = threading.Lock()
        self.lease.usage.on_change = self.changed.set
        try:
            threading.Thread(target=self._send, daemon=True).start()
        except RuntimeError:
            self.closed.set()

    def __call__(self, text, stage, *, draft_root=None):
        if not isinstance(text, str) or not isinstance(stage, str) or stage not in STAGES:
            return
        with self.lock:
            if not self.closed.is_set():
                if text and not self.first_text:
                    self.first_text = True
                    self.lease.event("first-text")
                    self.expedite.set()
                self.snapshot = (text, stage, draft_root)
                self.changed.set()

    def close(self):
        # Never wait on transport. Any request already on the wire is fenced by
        # the server's running-job, lease, owner and monotonic revision checks.
        with self.lock:
            self.closed.set()
            self.expedite.set()
            self.snapshot = None
            self.changed.set()

    def _send(self):
        sent, revision, next_at = None, 0, 0
        confirmed = base = None
        last_usage = failures = 0
        while self.changed.wait():
            # A stage or usage update just before the answer must not impose
            # its idle cadence on the first text. Preserve transport backoff.
            wake = self.closed if failures else self.expedite
            wake.wait(max(0, next_at - time.monotonic()))
            if self.closed.is_set() or self.lease.cancelled():
                return
            with self.lock:
                self.expedite.clear()
                self.changed.clear()
                snapshot = self.snapshot
            text, stage, draft_root = snapshot or ("", "正在处理", None)
            if draft_root is not None:
                from .workbench_appserver import public_text
                text = public_text(text, draft_root, partial=True)
            text = text.replace("\x00", "�")
            usage = self.lease.usage.snapshot()
            activity = self.activity.snapshot() if self.activity else None
            if activity and not self.first_public and self.activity.steps:
                self.first_public = True
                self.lease.event("first-public")
            frame = self.activity.frame if self.activity else None
            # The live endpoint already reports queued/running from the job.
            # Keep the first send slot free for actual activity.
            if (self.activity and not revision and not text and stage == "正在处理" and not frame
                    and not usage["tokens"] and not any(json.loads(activity).values())):
                continue
            if sent == (text, stage, activity, frame) and usage["tokens"] <= last_usage:
                continue
            if self.closed.is_set() or self.lease.cancelled():
                return
            revision += 1
            # Shorter intervals only while live public text is changing. Keep
            # idle tools, older servers and network retries on the old cadence.
            now = time.monotonic()
            streaming = self.activity and (text or now - self.activity.last_delta < PROGRESS_INTERVAL)
            # Only publish the newest real delta. Large transfers and slow
            # connections still have a single in-flight request.
            next_at = now + (0.035 if streaming else PROGRESS_INTERVAL)
            try:
                payload = {**self.lease.ticket, "revision": revision, "stage": stage, "text": text}
                if usage["tokens"] > last_usage:
                    payload["usage"] = usage
                started = time.monotonic()
                # Only reuse the event set acknowledged for this lease. A
                # changed frame or a draft needing parts requires a full swap.
                reusable = (sent and sent[2:] == (activity, frame)
                         and len(text) <= 60000 and len(text.encode("utf-16-le")) <= 120000)
                delta = (reusable and base == revision - 1 and sent[0] and text.startswith(sent[0]))
                if delta:
                    payload.update(base=base, text=text[len(sent[0]):])
                elif reusable and confirmed:
                    payload["snapshot"] = confirmed
                elif activity:
                    payload["activity"] = activity
                    if frame:
                        payload["frame"] = frame
                reply = self.site.post("live-progress" if activity else "progress", payload)
                if ("base" in payload or "snapshot" in payload) and reply.get("resync"):
                    confirmed = base = sent = None
                    self.changed.set()
                    continue
                base = reply.get("base") if isinstance(reply, dict) else None
                if not delta:
                    confirmed = reply.get("snapshot") if isinstance(reply, dict) else None
                if isinstance(reply, dict) and self.lease.points:
                    self.lease.usage.budget(reply.get("point_budget"), started)
                last_usage = usage["tokens"]
                sent = text, stage, activity, frame
                failures = 0
            except Rejected as exc:
                if exc.status == 400 and ("snapshot" in payload or "base" in payload):
                    # An older Pages release may be serving this request.
                    confirmed = base = sent = None
                    self.changed.set()
                    continue
                return
            except Exception:
                # A quiet tool may produce no further events after an outage.
                # Re-read the latest snapshot, never replay a turn or a delta.
                sent = None
                failures = min(4, failures + 1)
                next_at = time.monotonic() + PROGRESS_INTERVAL * 2 ** (failures - 1)
                self.changed.set()


def refresh_catalog(executor, root, stop, draining=None):
    try:
        executor.refresh_models(root, stop.is_set)
        return True
    except ExecutorOffline:
        (draining if draining is not None else stop).set()
        return False
    except Exception:
        # Discovery is optional during an outage. Never forward CLI diagnostics
        # or replace a complete snapshot with a partial or failed response.
        return False


def watch_catalog(executor, root, stop, draining=None):
    # A slow app-server must never block the 5 s heartbeat or a lease renewal.
    delay = MODEL_REFRESH
    while not stop.wait(delay) and (draining is None or not draining.is_set()):
        delay = MODEL_REFRESH if refresh_catalog(executor, root, stop, draining) else MODEL_RETRY


def monitor(site, executor, stop, draining):
    """Report readiness even while a document is rendering or a transfer stalls."""
    while not stop.wait(HEARTBEAT):
        try:
            if not executor.available():
                draining.set()
            if draining.is_set():
                site.heartbeat(False)
                return
            site.heartbeat(True, executor.catalog)
        except Unavailable:
            pass
        except Exception:
            draining.set()
            return


def renew_lease(site, lease, finished):
    """The other teacher and the global heartbeat never own this timer."""
    delay = RENEW
    while not finished.wait(delay) and not lease.cancelled():
        try:
            if time.monotonic() - lease.renewed >= RENEW:
                lease.renew(site)
            delay = max(0.01, RENEW - (time.monotonic() - lease.renewed))
        except Unavailable:
            lease.event("renew-unavailable")
            delay = min(HEARTBEAT, RENEW)
        except Exception:
            lease.event("renew-lost")
            lease.lost.set()
            return


def _cleanup_path(path):
    # LibreOffice creates dictionary profiles longer than Windows MAX_PATH.
    # Use the extended form only for host-generated private temp paths.
    if os.name != "nt":
        return path
    if (not path.is_absolute() or path.drive.startswith("\\\\") or path.resolve(strict=True) != path
            or path.is_junction() or path.is_symlink()):
        raise OSError("invalid worker directory")
    return "\\\\?\\" + str(path)


def _remove_stale_job(path):
    def retry_readonly(fn, name, error):
        # Windows marks some private profile folders (e.g. Documents)
        # read-only. Never alter a link target or another hardlink.
        info = os.lstat(name)
        flags = info.st_file_attributes
        if (fn not in (os.unlink, os.rmdir) or not isinstance(error, PermissionError)
                or not flags & stat.FILE_ATTRIBUTE_READONLY or flags & stat.FILE_ATTRIBUTE_REPARSE_POINT
                or not stat.S_ISDIR(info.st_mode) and info.st_nlink != 1):
            raise error
        os.chmod(name, stat.S_IWRITE, follow_symlinks=False)
        fn(name)

    if os.name == "nt":
        shutil.rmtree(_cleanup_path(path), onexc=retry_readonly)
    else:
        shutil.rmtree(path)


@contextlib.contextmanager
def workspace(site):
    """Lock per origin. Sweep interrupted task directories before advertising readiness."""
    origin = f"{site.host}:{site.port}".encode()
    root = Path(tempfile.gettempdir()).resolve() / ("ledu-wb-" + hashlib.sha256(origin).hexdigest()[:24])
    root.mkdir(mode=0o700, exist_ok=True)
    if root.resolve() != root or root.is_symlink():
        raise OSError
    lock = root / ".lock"
    if lock.is_symlink() or lock.resolve() != lock:
        raise OSError
    with lock.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        for child in root.iterdir():
            if (re.fullmatch(r"job-[a-zA-Z0-9_-]{8,32}", child.name)
                    and child.is_dir() and not child.is_symlink() and child.resolve() == child):
                _remove_stale_job(child)
        yield root


def _deliver(site, lease, action, body, headers, **options):
    """Only for idempotent parts and the same final result on the same lease."""
    if len(body) <= UPLOAD_BUFFER or not site.desktop:
        return lease.retry(lambda: site.request(action, body, headers, **options))

    # sendall's timeout covers its whole buffer. Give each block its own
    # no-progress timeout, without changing the HTTP body or using chunked
    # framing. A retry must start with a new iterator over the same bytes.
    headers = {**headers, "Content-Length": str(len(body))}

    def blocks():
        view = memoryview(body)
        for start in range(0, len(view), UPLOAD_BUFFER):
            if lease.cancelled():
                raise Cancelled
            yield view[start:start + UPLOAD_BUFFER]

    return lease.retry(lambda: site.request(action, blocks(), headers, **options))


def stage(site, lease, output, ids):
    json_headers = {**lease.headers, "Content-Type": "application/json"}
    meta = json.dumps({"name": output.path.name, "mime": output.mime, "size": output.size}).encode()
    # Reservation creates a new multipart upload and has no idempotency key.
    # Only its numbered parts and the completion of a known ID can be retried.
    if lease.cancelled():
        raise Cancelled
    upload = site.request("uploads", meta, json_headers)
    uid, part_size = upload.get("id"), upload.get("part_size")
    if not isinstance(uid, str) or not UUID.fullmatch(uid) or uid in ids:
        raise TaskError(OUTPUT_ERROR)
    ids.append(uid)
    if type(part_size) is not int or not 0 < part_size <= SMALL_BYTES:
        raise TaskError(OUTPUT_ERROR)
    path = "uploads/" + uid
    headers = {**lease.headers, "Content-Type": "application/octet-stream"}
    ready = False
    with output.path.open("rb") as source:
        for number, offset in enumerate(range(0, output.size, part_size), 1):
            if lease.cancelled():
                raise Cancelled
            if getattr(lease, "activity", None):
                lease.activity.check()
            length = min(part_size, output.size - offset)
            chunk = source.read(length)
            if len(chunk) != length:
                raise TaskError(OUTPUT_ERROR)
            part = f"{path}?part={number}"
            finish = offset + length == output.size and upload.get("inline_finish") is True
            result = _deliver(site, lease, part + ("&finish=1" if finish else ""), chunk, headers, method="PUT")
            ready = finish and result.get("ready") is True
            del chunk
        if source.read(1):
            raise TaskError(OUTPUT_ERROR)
    if not ready:
        lease.retry(lambda: site.request(path, b"{}", json_headers))


def result_body(site, lease, content, files):
    if len(files) <= 5 and sum(f.size for f in files) + len(content.encode()) <= SMALL_BYTES:
        return multipart(lease.result_fields(), "completed", content, files)
    ids = []
    try:
        for pos, output in enumerate(files, 1):
            if getattr(lease, "activity", None):
                lease.activity.check()
                lease.activity.delivery(f"上传成品 · {pos}/{len(files)}", "inProgress")
            previous = len(ids)
            try:
                stage(site, lease, output, ids)
            except Rejected as error:
                # Only a definite rejection of this file. A lost lease or
                # uncertain write must never trigger a different submission.
                if getattr(lease, "issues", None) is None or error.status not in (400, 413, 415, 422):
                    raise
                lease.issues.append("upload:" + output.path.name)
                if len(ids) > previous:
                    uid = ids.pop()
                    with contextlib.suppress(Rejected, Unavailable):
                        site.request("uploads/" + uid, None, lease.headers, method="DELETE")
        if getattr(lease, "activity", None):
            lease.activity.check()
            lease.activity.delivery(f"已上传 {len(ids)} 个成品", "completed")
        return multipart(lease.result_fields(), "completed", content, [], ids)
    except BaseException:
        # Do not delete after an uncertain final result: it may have committed.
        # Unreachable or revoked staging records are swept by the server.
        until = time.monotonic() + 5
        for uid in reversed(ids):
            if time.monotonic() >= until:
                break
            try:
                site.request("uploads/" + uid, None, lease.headers, method="DELETE")
            except (Rejected, Unavailable):
                break
        raise


def _rejection_body(lease, error):
    # Only a definite payload rejection permits replacing a successful
    # result. Auth failures, stale leases and uncertain writes keep their
    # original handling. The server fences this receipt by the same lease.
    if error.status not in (400, 413, 415, 422) or lease.cancelled():
        raise error
    lease.event("result-rejected", status=error.status)
    return multipart(lease.result_fields(), "failed", RESULT_REJECTED, [])


def process(site, executor, root, job, lease):
    with tempfile.TemporaryDirectory(prefix="job-", dir=_cleanup_path(root)) as temporary:
        # Keep the normal drive path for the CLI, PowerShell and model tools.
        task = (root / Path(temporary).name).resolve(strict=True)
        (task / "in").mkdir(mode=0o700)
        (task / "out").mkdir(mode=0o700)

        def load(item, target):
            if lease.progress:
                lease.progress("", "正在接收附件")
            if shutil.disk_usage(task).free < item["size"]:
                raise TaskError("本机暂存空间不足，请减少附件后重试。")
            lease.event("download")
            try:
                site.download(lease, item, target)
            except (Unavailable, OSError):
                raise TaskError(TRANSFER_ERROR) from None
            lease.event("downloaded")

        completed = False
        try:
            options = {}
            if (job.get("branch") or job.get("branch_chat")) and not getattr(executor, "local", False):
                raise TaskError("当前处理器不支持原生分支，原聊天已保留。")
            if getattr(executor, "uses_progress", False) is True:
                if job.get("live") and getattr(executor, "local", False) is True:
                    from .workbench_activity import Activity
                    lease.activity = Activity(site, lease, job)
                    threading.Thread(target=lease.activity.poll, daemon=True).start()
                lease.progress = options["progress"] = Progress(site, lease)
            model, effort = resolve_options(executor.catalog, job.get("model", "default"), job.get("effort", "default"))
            batch = partial(site.download_batch, lease) if isinstance(site, Site) and site.desktop else None
            messages = prepare(job["messages"], task, load, lease.cancelled, demo=executor.demo, batch=batch)
            # A deletion during download revokes the lease. Verify again before
            # passing any material to an executor, including text-only requests.
            lease.event("verify")
            lease.retry(lambda: lease.renew(site))
            if lease.usage.exhausted():
                raise TaskError("本周额度不足，本次任务未开始。")
            if lease.cancelled():
                raise Cancelled
            if lease.progress and any(m["files"] for m in messages):
                lease.progress("", "正在阅读附件")
            if getattr(executor, "uses_history", False) is True:
                from .workbench_tools import History
                def earlier(cursor):
                    return lease.retry(lambda: site.post("history", {**lease.ticket, "cursor": cursor}))
                history = History(job["messages"], job.get("next_cursor"), earlier, load)
                history.batch = batch
                options["history"] = history
            if getattr(executor, "uses_native", False) is True:
                options["job"] = job

                def poll_question(fields):
                    try:
                        response = site.post("question", {**lease.ticket, **fields})
                        if fields["questions"] and response.get("answers") is not None:
                            lease.renew(site)  # recheck revocation and budget before continuing
                    except Unavailable:
                        # The RPC relay owns both the question ID and any
                        # official auto-resolution deadline. Retry there.
                        return None
                    except Rejected as exc:
                        if exc.status in (401, 403, 409):
                            lease.lost.set()
                        raise
                    return response

                options["poll_question"] = poll_question
                # Recheck the lease after any deferred historical downloads.
                options["verify"] = lambda: lease.retry(lambda: lease.renew(site))
                options["check"] = lambda entry, **flags: lease.retry(
                    lambda: site.post("native-check", {"entries": [entry], **flags}))
            if job.get("options") and getattr(executor, "uses_options", False) is True:
                options["options"] = job["options"]
            if lease.activity:
                lease.activity.check()
            lease.event("execute")
            if getattr(executor, "uses_usage", False) is True:
                options["usage"] = lease.usage
            elif not executor.demo:
                # Older managed hosts have no per-call usage channel.
                lease.usage.begin()
            reply = executor.execute(task, messages, lease.cancelled, model=model, effort=effort, **options)
            if getattr(executor, "uses_usage", False) is True and not lease.usage.snapshot()["tokens"]:
                raise TaskError("本次未收到模型用量，暂时无法确认结果，请联系管理员。")
            if isinstance(executor, Demo) and site.demo:
                # Fixed fixture for the loopback demo only. Never bill a
                # production job using a synthetic token count.
                lease.usage.record(lease.usage.begin(), 1000)
            lease.event("collect")
            if lease.activity:
                lease.activity.check()
                if reply.get("files"):
                    lease.progress(reply.get("content", ""), "正在检查成品")
                    lease.activity.delivery(f"核验 {len(reply['files'])} 个成品", "inProgress")
            lease.sources = reply.get("sources", {})
            lease.issues = reply.get("issues")
            if lease.activity and "original" in reply:
                lease.activity.original = reply["original"]
            content, files = collect(task, reply, lease.cancelled)
            if lease.activity and files:
                lease.activity.delivery(f"已核验 {len(files)} 个成品", "completed")
            try:
                body, headers = result_body(site, lease, content, files)
                completed = True
            except Rejected as error:
                body, headers = _rejection_body(lease, error)
        except TaskError as error:
            lease.event("download-failed" if str(error) == TRANSFER_ERROR else "task-failed")
            body, headers = multipart(lease.result_fields(), "failed", str(error), [])
        except ExecutorOffline:
            lease.event("executor-offline")
            # Release a still-valid lease promptly. Never replay the model turn.
            if not lease.cancelled():
                failure = multipart(lease.result_fields(), "failed", INTERRUPTED, [])
                with contextlib.suppress(Rejected, Unavailable):
                    site.request("result", *failure)
            raise
        except (Rejected, Cancelled):
            raise
        except Exception:
            lease.event("interrupted")
            body, headers = multipart(lease.result_fields(), "failed", INTERRUPTED, [])
        finally:
            if lease.activity:
                lease.activity.closed.set()
                lease.activity.wake.set()
            if lease.progress:
                lease.progress.close()
                lease.progress = None
        # Body and staged IDs are already immutable. On Windows, deleting a
        # large, recently opened PDF can stall for over a minute. Acknowledge
        # before cleanup, but keep the slot and private scope until it ends.
        lease.event("return")
        try:
            receipt = _deliver(site, lease, "result", body, headers)
            if completed and lease.issues is not None and type(receipt.get("delivered")) is int:
                executor.delivered(job, receipt["delivered"])
        except Rejected as error:
            if not completed:
                raise  # Never replace a failed receipt with another failure.
            _deliver(site, lease, "result", *_rejection_body(lease, error))
        lease.event("acknowledged")
    lease.event("cleaned")


def _perform(site, executor, root, job, lease, draining):
    finished = threading.Event()
    lease.event("claimed")
    try:
        if draining.is_set():
            # Readiness was withdrawn while the non-idempotent claim was in
            # flight. Explicitly fail that lease without starting another turn.
            failure = multipart(lease.result_fields(), "failed", INTERRUPTED, [])
            lease.retry(lambda: site.request("result", *failure))
            return 2
        threading.Thread(target=renew_lease, args=(site, lease, finished), daemon=True).start()
        process(site, executor, root, job, lease)
        return 0
    except ExecutorOffline:
        draining.set()
        return 2
    except Rejected as error:
        lease.event("rejected", status=error.status)
        if error.status in (401, 403):
            draining.set()
            return 2
        return 1
    except (Cancelled, Unavailable):
        lease.event("shutdown" if lease.stop.is_set() else "cancelled")
        return 1
    except Exception:
        # Quarantine an unexpected worker failure. Let any unrelated job
        # finish and return its own result before restarting the worker.
        draining.set()
        return 2
    finally:
        finished.set()


def consume(site, executor, root, stop, draining, once):
    wake = threading.Event()
    active = set()
    fast_until = time.monotonic() + ACTIVE_SECONDS
    with ThreadPoolExecutor(max_workers=site.max_parallel, thread_name_prefix="workbench") as pool:
        try:
            while not stop.is_set():
                wake.clear()
                for done in tuple(active):
                    if done.done():
                        active.remove(done)
                        result = done.result()
                        if once:
                            return result
                        fast_until = time.monotonic() + ACTIVE_SECONDS
                if draining.is_set():
                    # No further claims. Existing jobs retain their own leases.
                    if not active:
                        return 2
                    wake.wait(0.2)
                    continue
                # A reduction only stops new claims. Active leases finish normally.
                capacity = min(site.parallel, site.max_parallel)
                if len(active) >= capacity:
                    wake.wait(0.2)
                    continue
                if not executor.available():
                    draining.set()
                    continue
                try:
                    request = {"parallel": capacity} if capacity > 1 else {}
                    fast = bool(active) or time.monotonic() < fast_until
                    if getattr(executor, "uses_native", False) is True:
                        request["native"] = True
                        if getattr(executor, "uses_manifest", False) is True:
                            request["manifest"] = True
                        if not once and getattr(executor, "local", False) is True:
                            request["wait"] = "active" if fast else "idle"
                    response = site.post("claim", request) if executor.catalog else {"job": None}
                    job = response["job"]
                    if job is not None:
                        lease = Lease(job, stop)
                        if stop.is_set():
                            break
                        future = pool.submit(_perform, site, executor, root, job, lease, draining)
                        active.add(future)
                        future.add_done_callback(lambda _: wake.set())
                        continue
                    if once:
                        return 0
                    if response.get("waited") is True:
                        continue
                    delay = POLL_ACTIVE if fast else POLL_IDLE
                except (Unavailable, Rejected) as error:
                    if isinstance(error, Rejected) and error.status in (401, 403):
                        draining.set()
                        continue
                    if once:
                        return 1
                    delay = 3
                until = time.monotonic() + delay
                while not stop.is_set() and not draining.is_set() and (left := until - time.monotonic()) > 0:
                    if wake.wait(min(left, 0.2)):
                        break
        except BaseException:
            stop.set()
            raise
    return 0


def run(site, executor, stop, once=False):
    try:
        return _run(site, executor, stop, once)
    finally:
        if getattr(executor, "local", False) is True:
            executor.idle.close()
        if isinstance(site, Site):
            site.close()


def _run(site, executor, stop, once):
    if isinstance(site, Site) and getattr(executor, "local", False) is True and not once:
        site.office = threading.Event()
    site.branch = getattr(executor, "local", False) is True and getattr(executor, "uses_native", False) is True
    parallel = not once and (executor.demo or getattr(executor, "uses_progress", False) is True)
    site.max_parallel = MAX_PARALLEL if parallel else 1
    with workspace(site) as root:
        if not executor.ready(root):
            return 2
        if not executor.demo:
            # Do not claim against stale state left on the site by a previous
            # process. Retry cold-start discovery without human intervention.
            while not stop.is_set() and not refresh_catalog(executor, root, stop):
                with contextlib.suppress(Unavailable):
                    site.heartbeat(False)
                if once or stop.wait(MODEL_RETRY):
                    return 1
                if not executor.ready(root):
                    return 2
        while not stop.is_set():
            try:
                site.heartbeat(True, executor.catalog)
                break
            except Unavailable:
                if once or stop.wait(3):
                    return 1
        draining = threading.Event()
        watchers = [threading.Thread(target=monitor, args=(site, executor, stop, draining), daemon=True)]
        if isinstance(site, Site) and site.office is not None:
            from .workbench_print_preview import watch_office
            watchers.append(threading.Thread(target=watch_office, args=(site, stop, draining, Lease), daemon=True))
        if not executor.demo and not once:
            watchers.append(threading.Thread(target=watch_catalog, args=(executor, root, stop, draining), daemon=True))
        if getattr(executor, "uses_native", False) is True and not once:
            watchers.append(threading.Thread(target=executor.sweep, args=(site, root, stop), daemon=True))
        for watcher in watchers:
            watcher.start()
        try:
            if not once and not executor.demo and not stop.is_set() and getattr(executor, "uses_warm_pool", False) is True:
                # Warming is optional. The normal cold path is still available.
                with contextlib.suppress(Exception):
                    executor.start_warm(root, stop)
            return consume(site, executor, root, stop, draining, once)
        finally:
            stop.set()
            if getattr(executor, "uses_warm_pool", False) is True:
                with contextlib.suppress(Exception):
                    executor.close_warm()
            for watcher in watchers:
                watcher.join()
            with contextlib.suppress(Rejected, Unavailable):
                site.heartbeat(False)


def watch_input(stop):
    try:
        while os.read(sys.stdin.fileno(), 1024):
            pass
    finally:
        stop.set()


def main():
    parser = argparse.ArgumentParser(description="乐读 AI 工作台后台程序")
    parser.add_argument("--base-url", required=True, help="乐读站点地址")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="只在本地回环地址处理合成测试材料")
    mode.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--native", action="store_true", help=argparse.SUPPRESS)
    mode.add_argument("--native-current-login", action="store_true", help="乐读正式站使用当前 Windows 用户和已登录的本机 Codex")
    mode.add_argument("--native-preview", action="store_true", help="仅本机合成站，使用原生 Codex，消耗真实额度")
    parser.add_argument("--once", action="store_true", help="最多处理一项任务后退出")
    parser.add_argument("--exit-on-stdin-close", action="store_true", help="预览服务关闭输入流后退出")
    args = parser.parse_args()
    stop = threading.Event()
    if args.exit_on_stdin_close:
        threading.Thread(target=watch_input, args=(stop,), daemon=True).start()
    try:
        key = os.environ.pop("WORKBENCH_WORKER_KEY", "")
        from .workbench_desktop import ORIGIN
        if args.native or args.desktop:
            print("旧执行入口已停用，请使用 --native-current-login。", file=sys.stderr)
            return 2
        production_native = args.native_current_login or (
            not args.demo and not args.native_preview and args.base_url.rstrip("/") == ORIGIN)
        if production_native or args.native_preview:
            from .workbench_native_session import Native
            from .workbench_desktop import desktop_key
            if os.name != "nt" or production_native and args.base_url.rstrip("/") != ORIGIN:
                return 2
            if production_native:
                enable_diagnostics(Path(os.environ["LOCALAPPDATA"]) / "LeduWorkbench")
                key = desktop_key()
                from .workbench_current_login import CurrentLogin
                executor = CurrentLogin()
            else:
                executor = Native()
            if args.native_preview:
                executor.home = executor.home.parent / "preview" / "codex"
        else:
            executor = Demo() if args.demo else Codex(IsolatedHost(args.base_url.rstrip("/")))
        if not args.demo and not executor.available():
            print("本机 Codex 工作环境尚未就绪，工作台保持离线。", file=sys.stderr)
            return 2
        site = Site(args.base_url, key, executor.demo or args.native_preview, desktop=production_native)
        if args.native_preview:
            executor.storage = executor.home.parent / str(site.port)
        return run(site, executor, stop, once=args.once)
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("工作台启动或连接失败，请检查地址、独立认证、运行环境及实例状态。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
