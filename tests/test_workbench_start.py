"""Windows supervisor tests. All shortcuts and workers live under a temporary root."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest


@unittest.skipUnless(os.name == "nt", "Windows startup shortcuts")
class Startup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="workbench start ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        automation = self.root / "automation"
        automation.mkdir()
        self.startup = self.root / "Fake Startup"
        self.startup.mkdir()
        self.link = self.startup / "Ledu AI Workbench.lnk"
        self.shell = os.path.join(os.environ["WINDIR"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
        self.script = automation / "start-workbench.ps1"
        source = (Path(__file__).resolve().parents[1] / "automation" / self.script.name).read_text()
        marker = "[Environment]::GetFolderPath('Startup')"
        self.assertEqual(source.count(marker), 1)
        source = source.replace(marker, "(Join-Path $root 'Fake Startup')")
        source = source.replace(r"D:\Program\anaconda3\python.exe", sys.executable.replace("'", "''"))
        self.script.write_text(source, encoding="utf-8-sig")
        (automation / "__init__.py").touch()
        (automation / "workbench_worker.py").write_text("""
import json, pathlib, sys
path = pathlib.Path('invocations')
first = not path.exists()
with path.open('a') as stream:
    print(json.dumps(sys.argv[1:]), file=stream)
if first and pathlib.Path('fail_once').exists():
    sys.exit(2)
sys.stdin.buffer.read()
pathlib.Path('done').touch()
""")

    def invoke(self, *options, success=True):
        result = subprocess.run([self.shell, "-NoProfile", "-NonInteractive", "-File", self.script, *options],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                timeout=55, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return result.stdout

    def wait_for_worker(self, count, mode="--native-current-login"):
        log = self.root / "invocations"
        for _ in range(200):
            lines = log.read_text().splitlines() if log.exists() else []
            if len(lines) >= count:
                self.assertEqual(len(lines), count)
                for line in lines:
                    self.assertEqual(json.loads(line), [mode, "--base-url",
                                                       "https://ledu-school-archive.pages.dev", "--exit-on-stdin-close"])
                return
            time.sleep(.1)
        self.fail("Mock worker did not start")

    def test_install_stop_and_uninstall(self):
        self.invoke("-Install")
        self.invoke("-Install")
        self.assertTrue(self.link.is_file())
        self.assertFalse((self.root / "invocations").exists())
        self.addCleanup(self.invoke, "-Stop")
        self.invoke()
        self.wait_for_worker(1)
        self.invoke("-Run")
        self.invoke()
        self.assertRegex(self.invoke("-Status"), rb"True\s+True")
        self.invoke("-Stop")
        self.assertTrue((self.root / "done").is_file())
        self.assertTrue(self.link.is_file())
        self.invoke("-Uninstall")
        self.invoke("-Uninstall")
        self.assertFalse(self.link.exists())
        self.assertRegex(self.invoke("-Status"), rb"False\s+False")
        self.wait_for_worker(1)

    def test_restarts_exited_worker_and_uninstall_stops_it(self):
        (self.root / "fail_once").touch()
        self.addCleanup(self.invoke, "-Stop")
        self.invoke()
        self.wait_for_worker(2)
        self.invoke("-Uninstall")
        self.assertTrue((self.root / "done").is_file())

    def test_native_start_and_stop_share_the_default_supervisor(self):
        self.addCleanup(self.invoke, "-Stop")
        self.invoke("-NativeCurrentLogin")
        self.wait_for_worker(1, "--native-current-login")
        self.invoke("-Run")
        self.invoke()
        self.assertRegex(self.invoke("-Status"), rb"False\s+True\s+None")
        self.invoke("-Stop")
        self.assertTrue((self.root / "done").is_file())
        self.wait_for_worker(1, "--native-current-login")

    def test_install_always_writes_only_the_native_shortcut(self):
        self.invoke("-Install")
        self.assertRegex(self.invoke("-Status"), rb"True\s+False\s+NativeCurrentLogin")
        self.invoke("-Install", "-NativeCurrentLogin")
        self.invoke("-Install", "-NativeCurrentLogin")
        self.assertRegex(self.invoke("-Status"), rb"True\s+False\s+NativeCurrentLogin")
        self.invoke("-Install")
        self.assertRegex(self.invoke("-Status"), rb"True\s+False\s+NativeCurrentLogin")
        self.invoke("-Install", "-NativeCurrentLogin")
        self.assertFalse((self.root / "invocations").exists())
        self.invoke("-Uninstall")
        self.assertFalse(self.link.exists())

    def test_other_script_native_shortcut_left_intact(self):
        self.invoke("-Install", "-NativeCurrentLogin")
        original = self.link.read_bytes()
        other = self.script.with_name("other-start.ps1")
        other.write_bytes(self.script.read_bytes())
        self.script = other
        for options in (("-Install",), ("-Install", "-NativeCurrentLogin"), ("-Status",), ("-Uninstall",)):
            self.invoke(*options, success=False)
            self.assertEqual(self.link.read_bytes(), original)

    def test_foreign_shortcut_left_intact(self):
        self.link.write_bytes(b"foreign shortcut")
        for option in ("-Install", "-Uninstall"):
            self.invoke(option, success=False)
            self.assertEqual(self.link.read_bytes(), b"foreign shortcut")
