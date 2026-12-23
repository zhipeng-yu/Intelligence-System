"""Local helper concurrency with synthetic child processes and no model calls."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from automation import workbench_desktop as desktop, workbench_execution as execution


class ProcessLimit(unittest.TestCase):
    def test_eight_chats_share_four_processes_and_waiting_lease_can_expire(self):
        full = threading.Barrier(5, timeout=5)
        release = threading.Event()
        revoke = threading.Event()
        waiting = {i: threading.Event() for i in range(4, 8)}
        started = []

        @contextmanager
        def child(argv, *, cwd, **kwargs):
            index = int(cwd.name)
            started.append(index)

            def communicate(data, timeout):
                if index < 4:
                    full.wait()
                    self.assertTrue(release.wait(6))
                return json.dumps(index).encode(), None

            yield SimpleNamespace(communicate=communicate, poll=lambda: 0, returncode=0)

        def run(index):
            checks = 0

            def cancelled():
                nonlocal checks
                checks += 1
                if index in waiting and checks > 1:
                    waiting[index].set()
                return index == 4 and revoke.is_set()

            root = Path(str(index))
            if index < 2:
                return execution.helper(root, {"action": "inspect"}, cancelled)
            if index < 4:
                return desktop.material(root, "extract", cancelled)
            # The wait exceeds the child runtime budget. Execution still gets
            # its full timeout once admitted, subject to the original lease.
            return json.loads(execution.communicate(root, ["mock"], {}, b"", cancelled, 0.1, "failed"))

        with patch.object(execution.subprocess, "Popen", side_effect=child), \
                patch.object(execution, "contain_windows_process", return_value=None), ThreadPoolExecutor(8) as pool:
            try:
                jobs = [pool.submit(run, i) for i in range(4)]
                full.wait()
                jobs.extend(pool.submit(run, i) for i in waiting)
                for event in waiting.values():
                    self.assertTrue(event.wait(2))
                revoke.set()
                with self.assertRaises(execution.Cancelled):
                    jobs[4].result(timeout=2)
                self.assertCountEqual(started, range(4))
            finally:
                release.set()
            expected = [0, 1, 2, 3, 5, 6, 7]
            self.assertEqual([jobs[i].result() for i in expected], expected)
            self.assertCountEqual(started, expected)

    def test_revocation_on_admission_and_spawn_errors_return_the_slot(self):
        with patch.object(execution, "_PROCESS_SLOTS", threading.BoundedSemaphore(1)) as slots, \
                patch.object(execution.subprocess, "Popen", side_effect=OSError) as launch:
            with self.assertRaises(execution.Cancelled):
                execution.communicate(Path("."), [], {}, b"", Mock(side_effect=[False, True]), 1, "failed")
            launch.assert_not_called()
            self.assertTrue(slots.acquire(blocking=False))
            slots.release()
            with self.assertRaises(OSError):
                execution.communicate(Path("."), [], {}, b"", lambda: False, 1, "failed")
            launch.assert_called_once()
            self.assertTrue(slots.acquire(blocking=False))
            slots.release()
