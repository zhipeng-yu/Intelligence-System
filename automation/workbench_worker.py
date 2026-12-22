"""Serial workbench consumer with separate loopback demo and managed CLI modes."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from .workbench_execution import Cancelled, Codex, Demo, ExecutorOffline, IsolatedHost, TaskError, collect, prepare


BASE = "/api/workbench/worker/"
HEARTBEAT = 5
RENEW = 20
LEASE_MARGIN = 75
REQUEST_TIMEOUT = 12
INTERRUPTED = "处理已中断，请稍后重新发送。"


class Unavailable(Exception):
    """Transport outcome unknown. Never retry a model call."""


class Rejected(Exception):
    def __init__(self, status):
        self.status = status


def multipart(ticket, status, content, files):
    boundary = secrets.token_hex(24)
    parts = []
    for field, value in {**ticket, "status": status, "content": content}.items():
        parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{field}"\r\n\r\n'
                      f'{value}\r\n').encode("utf-8"))
    for name, mime, data in files:
        parts.extend([(f'--{boundary}\r\nContent-Disposition: form-data; name="files"; '
                       f'filename="{name}"\r\nContent-Type: {mime}\r\n\r\n').encode("utf-8"),
                      data, b"\r\n"])
    parts.append(f"--{boundary}--\r\n".encode("ascii"))
    return b"".join(parts), {"Content-Type": "multipart/form-data; boundary=" + boundary}


class Site:
    def __init__(self, base_url, key, demo):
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
        self.connection = http.client.HTTPConnection if demo else http.client.HTTPSConnection

    def request(self, action, body, headers, attachment=None):
        # Direct, fixed-origin requests only. Do not follow redirects or inherit proxies.
        timeout = 3 if action in ("heartbeat", "renew", "claim") else REQUEST_TIMEOUT
        conn = self.connection(self.host, self.port, timeout=timeout)
        try:
            conn.request("GET" if attachment else "POST", BASE + action, body,
                         {**headers, "X-Workbench-Key": self.key})
            response = conn.getresponse()
            if response.status == 429 or response.status >= 500:
                raise Unavailable
            if not 200 <= response.status < 300:
                raise Rejected(response.status)
            if attachment:
                size = attachment["size"]
                if (response.getheader("Content-Length") != str(size)
                        or response.headers.get_content_type() != attachment["mime"]):
                    raise Unavailable
                data = response.read(size + 1)
                if len(data) != size:
                    raise Unavailable
                return data
            limit = 6 * 1024 * 1024
            data = response.read(limit + 1)
            if len(data) > limit:
                raise Unavailable
            reply = json.loads(data)
            if not isinstance(reply, dict) or (action != "claim" and reply.get("ok") is not True):
                raise Unavailable
            return reply
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise Unavailable from exc
        finally:
            conn.close()

    def post(self, action, payload):
        return self.request(action, json.dumps(payload).encode(), {"Content-Type": "application/json"})

    def heartbeat(self, ready):
        self.post("heartbeat", {"ready": ready, "demo": self.demo})

    def download(self, ticket, item):
        return self.request("files/" + item["id"], None, {
            "X-Job-Id": ticket["id"], "X-Job-Lease": ticket["lease"],
        }, item)


class Lease:
    def __init__(self, job, stop):
        self.ticket = {field: job[field] for field in ("id", "lease")}
        if (not re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}", self.ticket["id"])
                or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", self.ticket["lease"])):
            raise ValueError
        self.stop = stop
        self.started = self.renewed = time.monotonic()
        self.lost = threading.Event()

    def cancelled(self):
        now = time.monotonic()
        return (self.stop.is_set() or self.lost.is_set()
                or now - self.renewed >= LEASE_MARGIN or now - self.started >= 29 * 60)

    def retry(self, request):
        delay = 1
        deadline = time.monotonic() + 90
        while not self.cancelled() and time.monotonic() < deadline:
            try:
                return request()
            except Unavailable:
                self.lost.wait(delay)
                delay = min(5, delay * 2)
        raise Cancelled


def monitor(site, executor, stop, current):
    """Report readiness even while a document is rendering or a transfer stalls."""
    while not stop.wait(HEARTBEAT):
        if not executor.available():
            stop.set()
            break
        try:
            site.heartbeat(True)
        except Unavailable:
            pass
        except Rejected:
            stop.set()
            break
        lease = current()
        if not lease or lease.cancelled() or time.monotonic() - lease.renewed < RENEW:
            continue
        started = time.monotonic()
        try:
            site.post("renew", lease.ticket)
            lease.renewed = started
        except Rejected:
            lease.lost.set()
        except Unavailable:
            pass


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
                shutil.rmtree(child)
        yield root


def process(site, executor, root, job, lease):
    with tempfile.TemporaryDirectory(prefix="job-", dir=root) as temporary:
        task = Path(temporary).resolve()
        (task / "in").mkdir(mode=0o700)
        (task / "out").mkdir(mode=0o700)

        def load(item):
            return lease.retry(lambda: site.download(lease.ticket, item))

        try:
            messages = prepare(job["messages"], task, load, lease.cancelled, demo=executor.demo)
            # A deletion during download revokes the lease. Verify again before
            # passing any material to an executor, including text-only requests.
            lease.retry(lambda: site.post("renew", lease.ticket))
            if lease.cancelled():
                raise Cancelled
            reply = executor.execute(task, messages, lease.cancelled)
            content, files = collect(task, reply, lease.cancelled)
            status = "completed"
        except TaskError as error:
            status, content, files = "failed", str(error), []
        except (Rejected, Cancelled):
            raise
        except Exception:
            status, content, files = "failed", INTERRUPTED, []
    # Never rerun an uncertain execution. Retry only the exact same payload and lease.
    body, headers = multipart(lease.ticket, status, content, files)
    lease.retry(lambda: site.request("result", body, headers))


def run(site, executor, stop, once=False):
    with workspace(site) as root:
        if not executor.ready(root):
            return 2
        current = None
        while not stop.is_set():
            try:
                site.heartbeat(True)
                break
            except Unavailable:
                if once or stop.wait(3):
                    return 1
        watcher = threading.Thread(target=monitor, args=(site, executor, stop, lambda: current), daemon=True)
        watcher.start()
        try:
            while not stop.is_set():
                if not executor.available():
                    return 2
                try:
                    job = site.post("claim", {})["job"]
                    if job is not None:
                        current = Lease(job, stop)
                        process(site, executor, root, job, current)
                except Unavailable:
                    if once:
                        return 1
                except Rejected as error:
                    if error.status in (401, 403):
                        return 2
                    if once:
                        return 1
                except ExecutorOffline:
                    return 2
                except Cancelled:
                    if once:
                        return 1
                finally:
                    current = None
                if once or stop.wait(3):
                    break
        finally:
            stop.set()
            watcher.join()
            with contextlib.suppress(Rejected, Unavailable):
                site.heartbeat(False)
    return 0


def watch_input(stop):
    try:
        while os.read(sys.stdin.fileno(), 1024):
            pass
    finally:
        stop.set()


def main():
    parser = argparse.ArgumentParser(description="乐读 AI 工作台后台程序")
    parser.add_argument("--base-url", required=True, help="乐读站点地址")
    parser.add_argument("--demo", action="store_true", help="只在本地回环地址处理合成测试材料")
    parser.add_argument("--once", action="store_true", help="最多处理一项任务后退出")
    parser.add_argument("--exit-on-stdin-close", action="store_true", help="预览服务关闭输入流后退出")
    args = parser.parse_args()
    executor = Demo() if args.demo else Codex(IsolatedHost(args.base_url.rstrip("/")))
    if not args.demo and not executor.available():
        print("本机 Codex 工作环境尚未就绪，工作台保持离线。", file=sys.stderr)
        return 2
    stop = threading.Event()
    if args.exit_on_stdin_close:
        threading.Thread(target=watch_input, args=(stop,), daemon=True).start()
    try:
        site = Site(args.base_url, os.environ.pop("WORKBENCH_WORKER_KEY", ""), executor.demo)
        return run(site, executor, stop, once=args.once)
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("工作台启动或连接失败，请检查地址、独立认证、运行环境及实例状态。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
