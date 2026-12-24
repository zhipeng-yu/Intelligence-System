"""Offline checks for factory skill discovery and isolated script execution."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from automation import workbench_official_skills as official
from automation.workbench_execution import ExecutorOffline


class RegistrationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        runtime = patch.object(official, "_runtime", return_value=self.base / "dependencies")
        runtime.start()
        self.addCleanup(runtime.stop)
        self.skills = []
        self.root = self.base / "workspace"
        self.root.mkdir()
        for name in official._NAMES:
            package = name.partition(":")[0]
            folder = self.base / "plugins/openai-primary-runtime/plugins" / package / "skills" / package
            folder.mkdir(parents=True)
            path = folder / "SKILL.md"
            path.write_bytes(b"factory")
            self.skills.append({"name": name, "path": str(path), "enabled": True})
        self.rpc = Mock()
        self.rpc.call.return_value = {"data": [{"cwd": str(self.root), "skills": self.skills, "errors": []}]}

    def test_exact_read_only_roots(self):
        official.register(self.rpc, "cli", self.root)
        first, second = self.rpc.call.call_args_list
        self.assertEqual(first.args, ("skills/extraRoots/set",))
        self.assertEqual(first.kwargs["extraRoots"], [str(Path(s["path"]).parent) for s in self.skills])
        self.assertEqual(second.args, ("skills/list",))
        self.assertEqual(second.kwargs, {"cwds": [str(self.root)], "forceReload": True})
        self.assertTrue(all(Path(s["path"]).read_bytes() == b"factory" for s in self.skills))

    def test_missing_skill_does_not_fall_back_to_personal_cache(self):
        Path(self.skills[0]["path"]).unlink()
        with self.assertRaises(ExecutorOffline):
            official.register(self.rpc, "cli", self.root)
        self.rpc.call.assert_not_called()

    def test_disabled_duplicate_extra_or_untrusted_skill_rejects_catalog(self):
        original = self.skills[0]
        for changed in [dict(original, enabled=False), self.skills[1], dict(original, path="personal/SKILL.md"),
                        dict(original, pluginId="custom"), dict(original, dependencies={"tools": ["external"]})]:
            self.skills[0] = changed
            with self.assertRaises(ExecutorOffline):
                official.register(self.rpc, "cli", self.root)
        self.skills[0] = original
        self.skills.append(dict(original, name="spreadsheets:excel-live-control"))
        with self.assertRaises(ExecutorOffline):
            official.register(self.rpc, "cli", self.root)


@unittest.skipUnless(sys.platform == "win32", "requires Windows AppContainer")
class InstalledSkillTests(unittest.TestCase):
    def test_official_app_server_advertises_skills_and_exec_server_reads_originals(self):
        from automation.workbench_container import container
        from automation.workbench_desktop import installed_cli
        from automation.workbench_bridge import bridge
        from automation.workbench_native_session import check_home
        from automation.workbench_usage import Usage
        from tests.workbench_native_fixture import fixture, code, answer
        try:
            runtime = official._runtime(installed_cli())
        except ValueError:
            self.skipTest("requires installed Windows Codex and its primary runtime")
        plugins = runtime.parent / "plugins/openai-primary-runtime/plugins"
        paths = [plugins / name / "skills" / name / "SKILL.md"
                 for name in ("documents", "pdf", "spreadsheets", "presentations")]
        paths += [paths[0].parent / "render_docx.py", paths[-1].parent / "container_tools/render_presentation.mjs"]
        digest = sha256(b"".join(p.read_bytes() for p in paths)).hexdigest()
        # The fixture requests one canned command over synthetic samples.
        # No part of this command is constructed from a teacher's input.
        script = """from pathlib import Path
import hashlib, runpy, subprocess, sys
from docx import Document
from PIL import Image
from pptx import Presentation
from reportlab.pdfgen import canvas
paths = list(map(Path, %r))
runtime = runpy.run_path(str(paths[-1].parent / 'runtime_helpers.py'))
def run(*args):
    return subprocess.run(args, check=True, capture_output=True).stdout
doc = Document()
doc.add_heading('Example', level=1)
doc.save('sample.docx')
audit = paths[-2].parent / 'scripts/heading_audit.py'
assert b'Heading 1' in run(sys.executable, '-B', audit, 'sample.docx')
pdf = canvas.Canvas('sample.pdf')
pdf.drawString(20, 200, 'Example')
pdf.save()
run(runtime['runtime_binary']('pdftoppm'), '-png', '-singlefile', 'sample.pdf', 'page')
deck = Presentation()
deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = 'Sample'
deck.save('sample.pptx')
run(runtime['runtime_node'](), paths[-1], '--input', 'sample.pptx', '--output_dir', 'preview')
Path('sample.mjs').write_text('''import { createRequire } from "node:module";
import fs from "node:fs/promises";
const {Workbook, SpreadsheetFile, FileBlob} = createRequire(import.meta.url)("@oai/artifact-tool");
const book = Workbook.create();
const sheet = book.worksheets.add("Sample");
sheet.getRange("A1:A2").values = [[18],[24]];
sheet.getRange("A3").formulas = [["=SUM(A1:A2)"]];
book.recalculate();
const png = await book.render({sheetName:sheet.name, autoCrop:"all", scale:1, format:"png"});
await fs.writeFile("sheet.png", new Uint8Array(await png.arrayBuffer()));
await (await SpreadsheetFile.exportXlsx(book)).save("sheet.xlsx");
const saved = await SpreadsheetFile.importXlsx(await FileBlob.load("sheet.xlsx"));
if (saved.worksheets.getItem("Sample").getRange("A3").values[0][0] !== 42) throw Error("wrong sum");''')
run(runtime['runtime_node'](), 'sample.mjs')
for png in ['preview/slide-1.png', 'page.png', 'sheet.png']:
    with Image.open(png, formats=['PNG']) as im:
        im.verify()
print(hashlib.sha256(b''.join(p.read_bytes() for p in paths)).hexdigest())
""" % [str(p) for p in paths]
        observed = {}

        def synthetic(req):
            items = req["input"]
            if items[-1]["type"] in ("custom_tool_call_output", "function_call_output"):
                observed["read"] = digest in str(items[-1]["output"])
                return answer("Offline fixture")
            messages = json.dumps([i for i in items if i.get("role") == "developer"])
            observed["registered"] = all(name in messages for name in official._NAMES)
            observed["unrelated"] = "excel-live-control" in messages or "template-creator" in messages
            params = {"cmd": "@'\n" + script + "\n'@ | python -", "yield_time_ms": 30000}
            return code("text(await tools.exec_command(" + json.dumps(params) + "))")

        with fixture(reply=synthetic) as executor, tempfile.TemporaryDirectory() as folder:
            task = Path(folder).resolve()
            root = task / "work"
            root.mkdir()
            check_home(executor.home)

            def probe(rpc):
                official.register(rpc, executor.cli, root)
                model, effort = "gpt-6.2-sol", "medium"
                tid, env = rpc.open(connection, root, executor.home, "fixture", model, effort, None)
                return rpc.run(tid, env, [{"type": "text", "text": "Synthetic test."}],
                               model, effort, 0, Usage(), None, None, {}, lambda: None)

            with container(executor.cli, root) as child, bridge(child) as connection:
                executor.rpc(task, lambda: False, probe, 60)
        self.assertEqual(observed, {"registered": True, "unrelated": False, "read": True})
