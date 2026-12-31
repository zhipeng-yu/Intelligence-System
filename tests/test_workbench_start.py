"""Temporary Windows workers, shortcuts and uniquely named interactive test tasks."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid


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
        sources = Path(__file__).resolve().parents[1] / "automation"
        shutil.copyfile(sources / "workbench_launcher.py", automation / "workbench_launcher.py")
        source = (sources / self.script.name).read_text()
        marker = "[Environment]::GetFolderPath('Startup')"
        self.assertEqual(source.count(marker), 1)
        source = source.replace(marker, "(Join-Path $root 'Fake Startup')")
        self.task = "Ledu-AI-Workbench-test-" + uuid.uuid4().hex
        source = source.replace('"Ledu-AI-Workbench-$instance"', f'"{self.task}"')
        source = source.replace('Join-Path $env:LOCALAPPDATA "LeduWorkbench\\paused-$instance.txt"',
                                "Join-Path $root 'paused.txt'")
        self.assertIn(self.task, source)
        self.assertIn("Join-Path $root 'paused.txt'", source)
        source = source.replace(r"D:\Program\anaconda3\python.exe", sys.executable.replace("'", "''"))
        self.script.write_text(source, encoding="utf-8-sig")
        self.addCleanup(self.scheduler, "try { $folder.DeleteTask($name, 0) } catch [IO.FileNotFoundException] {}")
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

    def scheduler(self, command):
        script = ("$ErrorActionPreference='Stop'; $service=New-Object -ComObject Schedule.Service; "
                  "$service.Connect(); $folder=$service.GetFolder('\\'); "
                  f"$name='{self.task}'; " + command + "; exit 0")
        return subprocess.check_output([self.shell, "-NoProfile", "-NonInteractive", "-Command", script],
                                       timeout=20, creationflags=subprocess.CREATE_NO_WINDOW)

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

    def test_scheduled_recovery_after_interrupted_reboot_and_manual_stop(self):
        self.invoke("-Install")
        self.addCleanup(self.invoke, "-Uninstall")
        self.scheduler("""
            $task = $folder.GetTask($name).Definition
            $action = $task.Actions.Item(1)
            if ((Split-Path -Leaf $action.Path) -ne 'pythonw.exe' -or
                -not $action.Arguments.EndsWith('-Run -NativeCurrentLogin -Recover')) {
                throw 'Recovery must not start a console application'
            }
            $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
            $owners = @($identity.User.Value, $identity.Name)
            $principal = $task.Principal.UserId
            if ($principal -notin $owners) {
                $principal = [Security.Principal.NTAccount]::new($principal).Translate([Security.Principal.SecurityIdentifier]).Value
            }
            if ($task.Principal.LogonType -ne 3 -or $task.Settings.ExecutionTimeLimit -ne 'PT0S' -or
                $task.Settings.MultipleInstances -ne 2 -or $task.Settings.DisallowStartIfOnBatteries -or
                $task.Settings.StopIfGoingOnBatteries -or $task.Triggers.Count -ne 2 -or
                $principal -notin $owners -or
                -not ($task.Triggers | Where-Object { $_.Type -eq 9 -and $_.UserId -in $owners }) -or
                -not ($task.Triggers | Where-Object { $_.Type -eq 1 -and $_.Repetition.Interval -eq 'PT1M' })) {
                throw 'Unexpected recovery settings'
            }
        """)
        recovery = ("-Run", "-NativeCurrentLogin", "-Recover")
        self.invoke(*recovery)
        self.assertFalse((self.root / "invocations").exists())
        # Simulate a new sign-in. A previous session's manual pause must not persist.
        (self.root / "paused.txt").write_text("S-1-5-5-0-0")
        with subprocess.Popen([self.shell, "-NoProfile", "-NonInteractive", "-File", self.script, *recovery],
                              creationflags=subprocess.CREATE_NO_WINDOW) as supervisor:
            try:
                self.wait_for_worker(1)
                self.invoke(*recovery)
                self.wait_for_worker(1)
            finally:
                supervisor.kill()  # Only the fixture supervisor we just started.
        self.scheduler("[void]$folder.GetTask($name).Run($null)")
        self.wait_for_worker(2)
        self.invoke("-Stop")
        self.invoke(*recovery)
        self.wait_for_worker(2)
        self.invoke()
        self.wait_for_worker(3)
        self.assertRegex(self.invoke("-Status"), rb"True\s+True\s+NativeCurrentLogin\s+True")
        self.invoke("-Uninstall")
        self.invoke(*recovery)
        self.wait_for_worker(3)
        self.scheduler("try { $null=$folder.GetTask($name); throw 'Task leaked' } catch [IO.FileNotFoundException] {}")

    def test_windowless_signin_and_healthy_recovery_skips_powershell(self):
        from win32com.client import Dispatch
        self.invoke("-Install")
        self.addCleanup(self.invoke, "-Uninstall")
        link = Dispatch("WScript.Shell").CreateShortcut(str(self.link))
        self.assertEqual(Path(link.TargetPath).name.lower(), "pythonw.exe")
        self.assertTrue(link.Arguments.endswith("-Run -NativeCurrentLogin"))
        command = f'"{link.TargetPath}" {link.Arguments}'
        process = subprocess.Popen(command, cwd=link.WorkingDirectory)
        try:
            self.wait_for_worker(1)
            # A live supervisor must be detected without reading the PS script.
            unavailable = self.script.with_suffix(".absent")
            self.script.rename(unavailable)
            try:
                subprocess.run(command + " -Recover", cwd=self.root, check=True, timeout=8)
            finally:
                unavailable.rename(self.script)
            self.wait_for_worker(1)
        finally:
            self.invoke("-Stop")
            self.assertEqual(process.wait(timeout=15), 0)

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
