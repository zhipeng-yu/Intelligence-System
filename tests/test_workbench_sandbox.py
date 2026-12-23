"""Real offline CPython/WASI tests using synthetic files in temporary folders."""
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from automation import workbench_execution as execution
from automation import workbench_sandbox as sandbox
from automation.install_workbench_sandbox import fetch


class Boundaries(unittest.TestCase):
    def test_install_download_requires_the_exact_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "cache").mkdir()
            (root / "cache/sample").write_bytes(b"invalid")
            with self.assertRaises(ValueError):
                fetch(root, root / "cache", "https://example.invalid/sample", "00" * 32)

    def test_unavailable_never_uses_native_python(self):
        with patch.object(sandbox, "available", return_value=False), patch.object(execution, "communicate") as call:
            self.assertIn("尚未安装", sandbox.run(Path("."), "print(42)", lambda: False))
            call.assert_not_called()

    def test_already_cancelled(self):
        with self.assertRaises(execution.Cancelled):
            sandbox.run(Path("."), "print(42)", lambda: True)


@unittest.skipUnless(sandbox.available(), "install the pinned Windows WASI runtime first")
class RealSandbox(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.task = root / "task"
        self.source = self.task / "in/user-1.txt"
        self.source.parent.mkdir(parents=True)
        self.source.write_text("11,13,17", encoding="utf-8")
        self.out = self.task / "out"
        self.out.mkdir()
        self.marker = root / "other-teacher.txt"
        self.marker.write_text("private marker", encoding="utf-8")

    def execute(self, code):
        return sandbox.run(self.task, code, lambda: False)

    def test_files_survive_between_calls_and_are_deliverable(self):
        result = self.execute("""
from pathlib import Path
import os, statistics
numbers = list(map(int, Path('/in/user-1.txt').read_text().split(',')))
Path('draft').write_text('中位数 ' + str(statistics.median(numbers)))
print(os.getcwd(), sum(numbers))
""")
        self.assertEqual(result, "/work 41")
        result = self.execute("""
from pathlib import Path
import zipfile
data = Path('draft').read_text()
Path('/out/统计.txt').write_text(data)
with zipfile.ZipFile('/out/统计.zip', 'w') as z:
    z.writestr('统计.txt', data)
print(data)
""")
        self.assertEqual(result, "中位数 13")
        with zipfile.ZipFile(self.out / "统计.zip") as z:
            self.assertEqual(z.read("统计.txt").decode(), result)
        _, files = execution.collect(self.task, {"content": "完成", "files": ["统计.txt", "统计.zip"]}, lambda: False)
        self.assertEqual(len(files), 2)

    def test_no_credentials_outside_files_mutation_network_or_processes(self):
        with patch.dict(os.environ, {"LEDU_SYNTHETIC_PRIVATE": "never share"}):
            result = self.execute(f"""
import os, socket, subprocess
assert 'LEDU_SYNTHETIC_PRIVATE' not in os.environ
for op in [
    lambda: open({str(self.marker)!r}).read(),
    lambda: open('/work/../../other-teacher.txt').read(),
    lambda: open('/in/user-1.txt','w'),
    lambda: os.unlink('/in/user-1.txt'),
    lambda: os.rename('/in/user-1.txt', '/out/renamed.txt'),
    lambda: open('/usr/lib/touched','w'),
    lambda: os.link('/in/user-1.txt', '/out/link'),
    lambda: os.symlink('/in/user-1.txt', '/out/link'),
    lambda: open('/out/ads.txt:unsafe','w'),
    lambda: os.close(1),
    lambda: socket.socket(),
    lambda: subprocess.run(['cmd.exe','/c','echo','test']),
]:
    try:
        op()
    except (OSError, RuntimeError, AttributeError, NotImplementedError, ImportError):
        continue
    raise AssertionError('operation unexpectedly permitted')
print('isolated')
""")
        self.assertEqual(result, "isolated")
        self.assertEqual(self.source.read_text(), "11,13,17")
        self.assertEqual(self.marker.read_text(), "private marker")
        self.assertFalse(list(self.out.iterdir()))

    def test_refuse_existing_hardlink_and_bad_code(self):
        os.link(self.marker, self.out / "alias")
        self.assertEqual(self.execute("print(42)"), sandbox.ERROR)
        self.assertIn("无效", self.execute("a\0b"))

    def test_no_sparse_file_expansion_and_stdout_is_bounded(self):
        result = self.execute("""
with open('/out/padded.txt', 'wb', buffering=0) as f:
    f.seek(1024*1024)
    try:
        f.write(b'x')
    except OSError:
        print('denied')
print('a' * 100000)
""")
        self.assertTrue(result.startswith("denied"), result[:200])
        self.assertTrue(result.endswith(sandbox.TRUNCATED))
        self.assertEqual((self.out / "padded.txt").stat().st_size, 0)
        self.assertLess(len(result), sandbox.OUTPUT_LIMIT + 32)

    def test_memory_bound_and_legitimate_directory_changes(self):
        result = self.execute("""
from pathlib import Path
folder = Path('/work/data')
folder.mkdir()
(folder/'a').write_text('123')
(folder/'a').rename(folder/'b')
print((folder/'b').read_text())
(folder/'b').unlink()
folder.rmdir()
try:
    data = bytearray(450 * 1024 * 1024)
except MemoryError:
    print('memory bound')
""")
        self.assertEqual(result, "123\nmemory bound")

    def test_interrupt_and_timeout_do_not_run_to_completion(self):
        start = time.monotonic()
        with self.assertRaises(execution.Cancelled):
            sandbox.run(self.task, "while True: pass", lambda: time.monotonic() - start > 0.4)
        with patch.object(sandbox, "TIMEOUT_SECONDS", 0.3):
            self.assertEqual(self.execute("while True: pass"), execution.TIMEOUT)
        self.assertLess(time.monotonic() - start, 10)

    def test_error_is_guest_trace_only(self):
        result = self.execute("print(1/0)")
        self.assertIn("ZeroDivisionError", result)
        self.assertNotIn(str(self.task), result)
        self.assertNotIn(str(sandbox.runtime_path()), result)
