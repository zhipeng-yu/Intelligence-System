"""Single-use Codex threads. Idle clients have no teacher, files or user input."""
from __future__ import annotations

from concurrent.futures import Future
from pathlib import Path
import tempfile
import threading
import time

from .workbench_execution import ExecutorOffline, resolve_options
from .workbench_tools import Tools


class _Slot:
    idle = 8 * 60
    timeout = 45 + idle + 28 * 60

    def __init__(self, pool):
        self.pool = pool
        self.expires = time.monotonic() + 45
        self.task = None
        self.result = Future()

    def cancelled(self):
        if self.pool.closed.is_set() or self.pool.stop.is_set():
            return True
        if self.task is not None:
            return self.task[3]() or time.monotonic() >= self.task[4]
        return time.monotonic() >= self.expires

    def bind(self, child, specs):
        # Called only after the CLI proved isolation and the exact model/effort.
        with self.pool.changed:
            self.expires = time.monotonic() + self.idle
            self.child, self.specs = child, specs
            self.pool.ready.append(self)
            self.pool.changed.notify_all()
            try:
                while self.task is None:
                    if self.cancelled() or child.poll() is not None:
                        raise ValueError
                    self.pool.changed.wait(0.5)
                return self.task[:3]
            finally:
                self.pool.ready.remove(self)

    def run(self):
        try:
            from . import workbench_native
            self.options = resolve_options(self.pool.app.catalog, "default", "default")
            with tempfile.TemporaryDirectory(prefix="job-", dir=self.pool.root) as folder:
                cwd = Path(folder)
                # Advertise exactly the normal capabilities, with no history,
                # tool callbacks, task directories or teacher credentials bound.
                specs = Tools(cwd, self.cancelled, history=True, consult=True, native=workbench_native.available())
                result = self.pool.app.invoke(cwd, *self.options, None, self.cancelled, specs, warm=self)
            self.result.set_result(result)
        except Exception as error:
            if isinstance(error, ExecutorOffline):
                self.pool.offline.set()
            self.result.set_exception(error)
        finally:
            with self.pool.changed:
                if self.task is None and (not hasattr(self, "child") or time.monotonic() < self.expires):
                    self.pool.retry_at = time.monotonic() + 15
                self.pool.running.discard(self)
                self.pool.changed.notify_all()


class WarmPool:
    def __init__(self, app, root, stop):
        self.app, self.root, self.stop = app, root, stop
        self.changed = threading.Condition()
        self.closed = threading.Event()
        self.offline = threading.Event()
        self.running, self.ready = set(), []
        self.retry_at = 0
        self.refill = threading.Thread(target=self._replenish, daemon=True, name="workbench-prewarm")
        self.refill.start()

    def _replenish(self):
        while not self.closed.is_set() and not self.stop.is_set():
            with self.changed:
                while (not self.closed.is_set() and not self.stop.is_set() and
                       (time.monotonic() < self.retry_at or sum(x.task is None for x in self.running) >= 2)):
                    self.changed.wait(0.5)
                if self.closed.is_set() or self.stop.is_set() or self.offline.is_set():
                    return
                slot = _Slot(self)
                self.running.add(slot)
                try:
                    threading.Thread(target=slot.run, daemon=True, name="workbench-slot").start()
                except RuntimeError:
                    self.running.discard(slot)
                    self.retry_at = time.monotonic() + 15
                del slot
            # Stagger startup and bound the retry rate on failed setup.
            if self.closed.wait(0.3):
                return

    def submit(self, model, effort, payload, tools, progress, cancelled):
        with self.changed:
            for slot in self.ready:
                if (slot.options == (model, effort) and not slot.task and tools.specs == slot.specs
                        and not slot.cancelled() and slot.child.poll() is None and not cancelled()):
                    slot.task = payload, tools, progress, cancelled, time.monotonic() + 28 * 60
                    self.changed.notify_all()
                    break
            else:
                return None
        # Once assigned, never fall back or reissue even on a broken pipe.
        return slot.result.result()

    def close(self):
        self.closed.set()
        with self.changed:
            self.changed.notify_all()
            self.changed.wait_for(lambda: not self.running)
        self.refill.join()
