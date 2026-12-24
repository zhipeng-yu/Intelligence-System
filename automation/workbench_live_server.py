"""Keep a signed, initialized stdio process for the next turn of the same chat."""
from __future__ import annotations

from contextlib import suppress
from pathlib import Path
import subprocess
import tempfile
import threading
import time

from .workbench_appserver import Rpc


class Server:
    def __init__(self, executor, parent):
        self.folder = tempfile.TemporaryDirectory(prefix="job-", dir=parent, ignore_cleanup_errors=True)
        self.child = self.job = None
        self.number = 0
        self.timer = None
        try:
            cwd = Path(self.folder.name)
            args, env = executor.launch(cwd)
            self.child = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                          creationflags=subprocess.CREATE_NO_WINDOW)
            self.job = executor.contain(self.child)
        except BaseException:
            self.close()
            raise

    def kill(self):
        if self.job:
            self.job.Close()
            self.job = None
        if self.child and self.child.poll() is None:
            self.child.kill()

    def close(self):
        if self.timer:
            self.timer.cancel()
        self.kill()
        if self.child:
            self.child.wait()
            with suppress(OSError):
                self.child.stdin.close()
            self.child.stdout.close()
        self.folder.cleanup()

    def run(self, cancelled, fn):
        # New reader state per lease, monotonically increasing request ids on
        # the pipe. Never replay a turn after an ambiguous transport failure.
        rpc = None
        done = threading.Event()
        deadline = time.monotonic() + 60

        def watch():
            while not done.wait(.1):
                if cancelled() or (rpc is None and time.monotonic() >= deadline) or (
                        rpc and (rpc.failure or not rpc.healthy())):
                    self.kill()
                    return

        monitor = threading.Thread(target=watch, daemon=True)
        monitor.start()
        try:
            rpc = Rpc(self.child, cancelled, self.number)
            result = fn(rpc)
            # Only cache the transport after unloading the entire leased turn.
            # Background children must never outlive a lease.
            rpc.active = False
            if rpc.reusable and not cancelled():
                with suppress(KeyError, ValueError, OSError):
                    reply = rpc.call("thread/unsubscribe", threadId=rpc.turn[0])
                    if reply.get("status") == "unsubscribed":
                        self.number = rpc.number
                        return result, True
            return result, False
        except (ValueError, OSError):
            if rpc and rpc.failure:
                raise rpc.failure from None
            if self.child.poll() is not None:
                raise TimeoutError from None
            raise
        finally:
            done.set()
            if rpc:
                rpc.finished.set()
            monitor.join()


class IdleServers:
    """A timer only owns an idle server. Checkout transfers exclusive ownership."""
    def __init__(self):
        self.entries = {}
        self.lock = threading.Lock()

    def take(self, key):
        with self.lock:
            server = self.entries.pop(key, None)
            if server:
                server.timer.cancel()
        if server and server.child.poll() is not None:
            server.close()
            return None
        return server

    def put(self, key, server):
        def expire():
            with self.lock:
                if self.entries.get(key) is not server or server.timer is not timer:
                    return
                del self.entries[key]
            server.close()

        timer = threading.Timer(180, expire)
        timer.daemon = True
        with self.lock:
            server.timer = timer
            timer.start()
            self.entries[key] = server

    def close(self):
        with self.lock:
            idle, self.entries = self.entries, {}
        for server in idle.values():
            server.close()
