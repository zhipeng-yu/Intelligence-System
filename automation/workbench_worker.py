"""Serial workbench consumer with separate loopback, desktop and managed modes."""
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

from .workbench_execution import (
    OUTPUT_ERROR, Cancelled, Codex, Demo, ExecutorOffline, IsolatedHost, TaskError,
    collect, prepare, resolve_options,
)


BASE = "/api/workbench/worker/"
HEARTBEAT = 5
MODEL_REFRESH = 30 * 60
MODEL_RETRY = 60
RENEW = 20
LEASE_MARGIN = 75
REQUEST_TIMEOUT = 12
SMALL_BYTES = 50 * 1024 * 1024
READ_BUFFER = 256 * 1024
UUID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
INTERRUPTED = "处理已中断，请稍后重新发送。"


class Unavailable(Exception):
    """Transport outcome unknown. Never retry a model call."""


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

    def request(self, action, body, headers, *, method="POST", transfer=None):
        # Direct, fixed-origin requests only. Do not follow redirects or inherit proxies.
        timeout = 3 if action in ("heartbeat", "renew") else REQUEST_TIMEOUT
        conn = self.connection(self.host, self.port, timeout=timeout)
        try:
            conn.request(method, BASE + action, body,
                         {**headers, "X-Workbench-Key": self.key})
            response = conn.getresponse()
            if response.status == 429 or response.status >= 500:
                raise Unavailable
            if not 200 <= response.status < 300:
                raise Rejected(response.status)
            if transfer:
                item, target, cancelled = transfer
                remaining = item["size"]
                if (response.getheader("Content-Length") not in (str(remaining), None)
                        or response.headers.get_content_type() != item["mime"]):
                    raise Unavailable
                while remaining:
                    if cancelled():
                        raise Cancelled
                    chunk = response.read(min(remaining, READ_BUFFER))
                    if not chunk:
                        raise Unavailable
                    try:
                        target.write(chunk)
                    except OSError:
                        raise TaskError("本机无法暂存附件，请释放磁盘空间后重试。") from None
                    remaining -= len(chunk)
                if response.read(1):
                    raise Unavailable
                return
            # Up to 12 pairs of messages, each with 500 Unicode file names.
            limit = (24 if action in ("claim", "history") else 1) * 1024 * 1024
            data = response.read(limit + 1)
            if len(data) > limit:
                raise Unavailable
            reply = json.loads(data)
            if not isinstance(reply, dict) or (action not in ("claim", "uploads") and reply.get("ok") is not True):
                raise Unavailable
            return reply
        except (http.client.HTTPException, OSError, ValueError) as exc:
            raise Unavailable from exc
        finally:
            conn.close()

    def post(self, action, payload):
        return self.request(action, json.dumps(payload, ensure_ascii=False).encode(), {"Content-Type": "application/json"})

    def heartbeat(self, ready, catalog=None):
        data = {"ready": ready, "demo": self.demo}
        if ready:
            data["catalog"] = catalog or []
        self.post("heartbeat", data)

    def download(self, lease, item, target):
        target.seek(0)
        target.truncate()
        return self.request("files/" + item["id"], None, lease.headers,
                            method="GET", transfer=(item, target, lease.cancelled))


class Lease:
    def __init__(self, job, stop):
        self.ticket = {field: job[field] for field in ("id", "lease")}
        if (not UUID.fullmatch(self.ticket["id"])
                or not re.fullmatch(r"[a-zA-Z0-9_-]{43}", self.ticket["lease"])):
            raise ValueError
        self.headers = {"X-Job-Id": self.ticket["id"], "X-Job-Lease": self.ticket["lease"]}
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


def refresh_catalog(executor, root, stop):
    try:
        executor.refresh_models(root, stop.is_set)
        return True
    except ExecutorOffline:
        stop.set()
        return False
    except Exception:
        # Discovery is optional during an outage. Never forward CLI diagnostics
        # or replace a complete snapshot with a partial or failed response.
        return False


def watch_catalog(executor, root, stop):
    # A slow app-server must never block the 5 s heartbeat or a lease renewal.
    delay = MODEL_REFRESH
    while not stop.wait(delay):
        delay = MODEL_REFRESH if refresh_catalog(executor, root, stop) else MODEL_RETRY


def monitor(site, executor, stop, current):
    """Report readiness even while a document is rendering or a transfer stalls."""
    while not stop.wait(HEARTBEAT):
        if not executor.available():
            stop.set()
            break
        try:
            site.heartbeat(True, executor.catalog)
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


def stage(site, lease, output, ids):
    json_headers = {**lease.headers, "Content-Type": "application/json"}
    meta = json.dumps({"name": output.path.name, "mime": output.mime, "size": output.size}).encode()
    upload = lease.retry(lambda: site.request("uploads", meta, json_headers))
    uid, part_size = upload.get("id"), upload.get("part_size")
    if not isinstance(uid, str) or not UUID.fullmatch(uid) or uid in ids:
        raise TaskError(OUTPUT_ERROR)
    ids.append(uid)
    if type(part_size) is not int or not 0 < part_size <= SMALL_BYTES:
        raise TaskError(OUTPUT_ERROR)
    path = "uploads/" + uid
    headers = {**lease.headers, "Content-Type": "application/octet-stream"}
    with output.path.open("rb") as source:
        for number, offset in enumerate(range(0, output.size, part_size), 1):
            if lease.cancelled():
                raise Cancelled
            length = min(part_size, output.size - offset)
            chunk = source.read(length)
            if len(chunk) != length:
                raise TaskError(OUTPUT_ERROR)
            part = f"{path}?part={number}"
            lease.retry(lambda: site.request(part, chunk, headers, method="PUT"))
            del chunk
        if source.read(1):
            raise TaskError(OUTPUT_ERROR)
    lease.retry(lambda: site.request(path, b"{}", json_headers))


def result_body(site, lease, content, files):
    if len(files) <= 5 and sum(f.size for f in files) <= SMALL_BYTES:
        return multipart(lease.ticket, "completed", content, files)
    ids = []
    try:
        for output in files:
            stage(site, lease, output, ids)
        return multipart(lease.ticket, "completed", content, [], ids)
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


def process(site, executor, root, job, lease):
    with tempfile.TemporaryDirectory(prefix="job-", dir=root) as temporary:
        task = Path(temporary).resolve()
        (task / "in").mkdir(mode=0o700)
        (task / "out").mkdir(mode=0o700)

        def load(item, target):
            if shutil.disk_usage(task).free < item["size"]:
                raise TaskError("本机暂存空间不足，请减少附件后重试。")
            lease.retry(lambda: site.download(lease, item, target))

        try:
            model, effort = resolve_options(executor.catalog, job.get("model", "default"), job.get("effort", "default"))
            messages = prepare(job["messages"], task, load, lease.cancelled, demo=executor.demo)
            # A deletion during download revokes the lease. Verify again before
            # passing any material to an executor, including text-only requests.
            lease.retry(lambda: site.post("renew", lease.ticket))
            if lease.cancelled():
                raise Cancelled
            options = {}
            if getattr(executor, "uses_history", False) is True:
                from .workbench_tools import History
                def earlier(cursor):
                    return lease.retry(lambda: site.post("history", {**lease.ticket, "cursor": cursor}))
                options["history"] = History(job["messages"], job.get("next_cursor"), earlier, load)
            reply = executor.execute(task, messages, lease.cancelled, model=model, effort=effort, **options)
            content, files = collect(task, reply, lease.cancelled)
            body, headers = result_body(site, lease, content, files)
        except TaskError as error:
            body, headers = multipart(lease.ticket, "failed", str(error), [])
        except ExecutorOffline:
            # Release a still-valid lease promptly. Never replay the model turn.
            if not lease.cancelled():
                failure = multipart(lease.ticket, "failed", INTERRUPTED, [])
                with contextlib.suppress(Rejected, Unavailable):
                    site.request("result", *failure)
            raise
        except (Rejected, Cancelled):
            raise
        except Exception:
            body, headers = multipart(lease.ticket, "failed", INTERRUPTED, [])
    # Never rerun an uncertain execution. Retry only the exact same payload and lease.
    lease.retry(lambda: site.request("result", body, headers))


def run(site, executor, stop, once=False):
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
        current = None
        while not stop.is_set():
            try:
                site.heartbeat(True, executor.catalog)
                break
            except Unavailable:
                if once or stop.wait(3):
                    return 1
        watchers = [threading.Thread(target=monitor, args=(site, executor, stop, lambda: current), daemon=True)]
        if not executor.demo and not once:
            watchers.append(threading.Thread(target=watch_catalog, args=(executor, root, stop), daemon=True))
        for watcher in watchers:
            watcher.start()
        try:
            while not stop.is_set():
                if not executor.available():
                    return 2
                try:
                    job = site.post("claim", {})["job"] if executor.catalog else None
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
            for watcher in watchers:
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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="只在本地回环地址处理合成测试材料")
    mode.add_argument("--desktop", action="store_true", help="仅连接乐读正式站，使用本机 Codex 临时对话")
    parser.add_argument("--once", action="store_true", help="最多处理一项任务后退出")
    parser.add_argument("--exit-on-stdin-close", action="store_true", help="预览服务关闭输入流后退出")
    args = parser.parse_args()
    stop = threading.Event()
    if args.exit_on_stdin_close:
        threading.Thread(target=watch_input, args=(stop,), daemon=True).start()
    try:
        key = os.environ.pop("WORKBENCH_WORKER_KEY", "")
        if args.desktop:
            from .workbench_desktop import Desktop, ORIGIN, desktop_key
            if args.base_url.rstrip("/") != ORIGIN or os.name != "nt":
                return 2
            executor = Desktop()
            key = desktop_key()
        else:
            executor = Demo() if args.demo else Codex(IsolatedHost(args.base_url.rstrip("/")))
        if not args.demo and not executor.available():
            print("本机 Codex 工作环境尚未就绪，工作台保持离线。", file=sys.stderr)
            return 2
        site = Site(args.base_url, key, executor.demo)
        return run(site, executor, stop, once=args.once)
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("工作台启动或连接失败，请检查地址、独立认证、运行环境及实例状态。", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
