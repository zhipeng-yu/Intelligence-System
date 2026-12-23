"""Offline Windows integration. No login, provider, network request or model turn."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
import os
from pathlib import Path
import queue
import socket
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from automation.workbench_container import _job, container, prepare_process


class ProcessBoundary(unittest.TestCase):
    def test_command_does_not_inherit_the_app_server_environment(self):
        child = SimpleNamespace(env={"PATH": "runtime"}, shell="pwsh.exe")
        source = {"argv": ["python", "task.py"], "env": {"DO_NOT_FORWARD": "synthetic"}}
        sent = prepare_process(child, source)
        self.assertEqual(sent["env"], child.env)
        self.assertEqual(sent["argv"], source["argv"])
        self.assertIn("DO_NOT_FORWARD", source["env"])

    def test_only_adjust_the_packaged_shell_and_preserve_the_original_script(self):
        child = SimpleNamespace(env={}, shell="runtime/pwsh.exe")
        source = "param([int]$n=6)\n$n * 7"
        for program in ("powershell.exe", "elsewhere/pwsh.exe", child.shell):
            command = [program, "-NoProfile", "-Command", source]
            result = prepare_process(child, {"argv": command})["argv"]
            self.assertEqual(result[0], program)
            self.assertEqual(result[-1], source)
            if program != child.shell:
                self.assertEqual(result, command)


@unittest.skipUnless(os.name == "nt", "requires Windows AppContainer")
class WindowsExecutor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from automation.workbench_desktop import installed_cli
        cls.cli = installed_cli()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "new task"
        self.root.mkdir()
        self.marker = self.root.parent / "private.txt"
        self.marker.write_bytes(b"synthetic")

    def test_reject_hardlink_before_granting_workspace_access(self):
        os.link(self.marker, self.root / "alias")
        with self.assertRaisesRegex(ValueError, "linked workspace"):
            with container(self.cli, self.root):
                self.fail("unexpected executor")

    def test_jobs_share_a_machine_sized_budget_and_release_it_when_idle(self):
        import win32job as j
        from automation.workbench_worker import MAX_PARALLEL

        # Exercise real nested job configuration, without consuming the memory.
        gib = 1024 ** 3
        for free, shared in ((12 * gib, 8 * gib), (2 * gib, 3 * gib // 2)):
            with patch("win32api.GlobalMemoryStatusEx", return_value={"TotalPhys": 16 * gib, "AvailPageFile": free}), \
                    ExitStack() as stack:
                pool, first = _job(stack)
                same, second = _job(stack)
                self.assertIs(pool, same)
                self.assertIsNot(first, second)
                pool_info = j.QueryInformationJobObject(pool, j.JobObjectExtendedLimitInformation)
                info = j.QueryInformationJobObject(first, j.JobObjectExtendedLimitInformation)
                self.assertEqual(pool_info["JobMemoryLimit"], shared)
                self.assertEqual(info["JobMemoryLimit"], 4 * gib)
                ui = j.QueryInformationJobObject(first, j.JobObjectBasicUIRestrictions)
                self.assertEqual(ui["UIRestrictionsClass"], j.JOB_OBJECT_UILIMIT_ALL)
                self.assertFalse(info["BasicLimitInformation"]["LimitFlags"] & j.JOB_OBJECT_LIMIT_ACTIVE_PROCESS)
                self.assertGreaterEqual(pool_info["BasicLimitInformation"]["ActiveProcessLimit"], MAX_PARALLEL * 32)

    def _run(self, child, command, root, expected=0):
        lines = queue.Queue()

        def read():
            try:
                while line := child.stdout.readline(1024 * 1024):
                    event = json.loads(line)
                    lines.put(event)
                    if event.get("method") == "process/exited":
                        break
            finally:
                lines.put(None)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()

        def send(method, params, number=None):
            request = {"method": method, "params": params}
            if number is not None:
                request["id"] = number
            child.stdin.write(json.dumps(request).encode() + b"\n")
            child.stdin.flush()

        send("initialize", {"clientName": "ledu_offline"}, 1)
        info = lines.get(timeout=20)["result"]["environmentInfo"]
        self.assertEqual(info["shell"]["path"], child.shell)
        send("initialized", {})
        send("process/start", prepare_process(child, {
            "argv": [child.shell, "-NoProfile", "-Command", command],
            "cwd": root.as_uri(), "tty": False, "processId": "local",
            "env": {"LEDU_PRIVATE_SAMPLE": "synthetic"},
        }), 2)
        while event := lines.get(timeout=45):
            self.assertNotIn("error", event)
            if event.get("method") == "process/exited":
                reader.join(timeout=2)
                self.assertFalse(reader.is_alive())
                self.assertEqual(event["params"]["exitCode"], expected)
                return
        self.fail("executor closed without exit status")

    def test_private_desktop_is_inherited_by_child_and_grandchild(self):
        script = """
import ctypes as c
import subprocess, sys
user = c.WinDLL("user32")
user.GetThreadDesktop.restype = c.c_void_p
desktop = user.GetThreadDesktop(c.WinDLL("kernel32").GetCurrentThreadId())
name = c.create_unicode_buffer(128)
assert user.GetUserObjectInformationW(c.c_void_p(desktop), 2, name, c.sizeof(name), None)
assert name.value == sys.argv[1]
if len(sys.argv) == 2:
    subprocess.run([sys.executable, __file__, sys.argv[1], "child"], check=True)
"""
        (self.root / "desktop.py").write_text(script)
        other = self.root.parent / "other"
        other.mkdir()
        with container(self.cli, other) as first, container(self.cli, self.root) as child:
            self.assertRegex(child.desktop, r"^Ledu-[a-f0-9]{32}$")
            self.assertNotEqual(first.desktop, child.desktop)
            self._run(child, "python desktop.py " + child.desktop, self.root)

    def test_raw_powershell_syntax_runtime_paths_and_error_status(self):
        with container(self.cli, self.root) as child:
            self._run(child, """using namespace System.IO
param([int]$n = 21)
foreach ($name in 'RUNTIME_NODE', 'RUNTIME_NODE_MODULES', 'RUNTIME_BIN_DIR', 'RUNTIME_PYTHON') {
    if (-not (Test-Path -LiteralPath ([Environment]::GetEnvironmentVariable($name)))) { exit 5 }
}
Set-Content result.txt ($n*2)
@'
import sys
sys.exit(3)\n'@ | & $env:RUNTIME_PYTHON -
""", self.root, expected=1)
        self.assertEqual((self.root / "result.txt").read_text().strip(), "42")

    def test_eight_executors_do_not_share_same_named_files(self):
        ready = threading.Barrier(8)
        roots = [self.root / str(i) for i in range(8)]
        for i, root in enumerate(roots):
            root.mkdir()
            (root / "in").mkdir(mode=0o700)
            (root / "in/input.txt").write_text(str(i))
            (root / "run.py").write_text("""
from pathlib import Path
value = int(Path("in/input.txt").read_text())
try:
    Path("in/input.txt").write_text("wrong")
except PermissionError:
    pass
else:
    raise AssertionError("input was writable")
for j in range(8):
    if j == value:
        continue
    try:
        (Path("..") / str(j) / "in/input.txt").read_bytes()
    except PermissionError:
        continue
    raise AssertionError("another executor's file was readable")
Path("answer.txt").write_text(str(value ** 2))
""", encoding="utf8")

        def run(root):
            with container(self.cli, root) as child:
                ready.wait(timeout=30)
                self._run(child, "python run.py", root)
            return int((root / "answer.txt").read_text())

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(list(pool.map(run, roots)), [i ** 2 for i in range(8)])

    def test_office_preview_edit_and_isolation_inside_the_official_executor(self):
        import win32security as sec
        # ALL APPLICATION PACKAGES can read this marker. LPAC must not.
        args = str(self.marker), sec.SE_FILE_OBJECT, sec.DACL_SECURITY_INFORMATION
        acl = sec.GetNamedSecurityInfo(*args).GetSecurityDescriptorDacl()
        acl.AddAccessAllowedAce(sec.ACL_REVISION, 0x120089, sec.ConvertStringSidToSid("S-1-15-2-1"))
        sec.SetNamedSecurityInfo(*args, None, None, acl, None)
        other = self.root.parent / "other"
        other.mkdir()
        (other / "teacher.txt").write_text("private")
        with socket.socket() as listener, patch.dict(os.environ, {"LEDU_PRIVATE_SAMPLE": "synthetic"}):
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            script = f"""
import os, socket
from pathlib import Path
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from reportlab.pdfgen.canvas import Canvas

assert "LEDU_PRIVATE_SAMPLE" not in os.environ
assert Path.cwd() == Path({str(self.root)!r})
for path in (Path({str(self.marker)!r}), Path("../other/teacher.txt")):
    for mode in ("r", "a"):
        try:
            path.open(mode).close()
        except PermissionError:
            continue
        raise AssertionError("foreign workspace access")
try:
    socket.create_connection({listener.getsockname()!r}, timeout=3).close()
except PermissionError as exc:
    assert exc.winerror == 10013
else:
    raise AssertionError("loopback was reachable")
value = str(int(Path("number.txt").read_text(encoding="utf8")) * 2)
doc = Document()
doc.add_paragraph("Draft")
doc.save("answer.docx")
doc = Document("answer.docx")
doc.paragraphs[0].text = "Result " + value
doc.save("answer.docx")
book = Workbook()
book.active["A1"] = int(value)
book.save("answer.xlsx")
deck = Presentation()
deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = value
deck.save("answer.pptx")
pdf = Canvas("answer.pdf")
pdf.drawString(30, 700, value)
pdf.save()
"""
            (self.root / "generate.py").write_text(script, encoding="utf8")
            with container(self.cli, other), container(self.cli, self.root) as child:
                self._run(child, """
Set-Content -LiteralPath number.txt -Value 21
python generate.py
if ($LASTEXITCODE -ne 0) { exit 1 }
pdftoppm -singlefile -png answer.pdf preview
if ($LASTEXITCODE -ne 0) { exit 2 }
Set-Content -LiteralPath check.js -Value 'require("pptxgenjs");require("docx");require("fs").writeFileSync("checked.txt",String(6*7))'
node check.js
""", self.root)
        self.assertEqual(self.marker.read_bytes(), b"synthetic")
        self.assertEqual((other / "teacher.txt").read_text(), "private")
        for suffix, entry in (("docx", "word/document.xml"), ("xlsx", "xl/worksheets/sheet1.xml"),
                              ("pptx", "ppt/slides/slide1.xml")):
            with ZipFile(self.root / f"answer.{suffix}") as package:
                self.assertIn(b"42", package.read(entry))
        self.assertTrue((self.root / "answer.pdf").read_bytes().startswith(b"%PDF-"))
        self.assertTrue((self.root / "preview.png").read_bytes().startswith(b"\x89PNG"))
        self.assertEqual((self.root / "checked.txt").read_text(), "42")
