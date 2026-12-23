"""Offline Windows preview checks. All Office work runs in the private executor."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from automation import workbench_office as office


class OfficeInstallationTests(unittest.TestCase):
    def test_digest_covers_names_content_and_rejects_hard_links(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original = root / "a"
            original.write_bytes(b"one")
            digest = office._digest(root)
            original.write_bytes(b"two")
            self.assertNotEqual(digest, office._digest(root))
            original.write_bytes(b"one")
            other = original.rename(root / "b")
            self.assertNotEqual(digest, office._digest(root))
            os.link(other, original)
            with self.assertRaises(ValueError):
                office._digest(root)

    def test_only_expected_files_are_exposed(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(office, "_base", return_value=Path(folder)), \
                patch.object(office, "_launcher", return_value=b"expected"), patch.object(office, "_verified"):
            kit = Path(folder) / "kit"
            self.assertIsNone(office.launcher_dir(None))
            kit.mkdir()
            for name, data in office._files(None).items():
                (kit / name).write_bytes(data)
            self.assertEqual(office.launcher_dir(None), kit)
            (kit / "other.exe").write_bytes(b"other")
            self.assertIsNone(office.launcher_dir(None))
            (kit / "other.exe").unlink()
            (kit / "sitecustomize.py").write_bytes(b"changed")
            self.assertIsNone(office.launcher_dir(None))


@unittest.skipUnless(sys.platform == "win32", "requires Windows AppContainer")
class WordPreviewTests(unittest.TestCase):
    def test_factory_renderer_exports_pages_and_rerenders_local_revision(self):
        from automation.workbench_container import container, _runtime
        from automation.workbench_desktop import installed_cli
        from tests.test_workbench_container import WindowsExecutor
        if not (office._base() / "kit").is_dir():
            self.skipTest("optional LibreOfficeKit preview is not installed")
        cli = installed_cli()
        runtime = _runtime(cli)
        kit = office.launcher_dir(runtime)
        self.assertIsNotNone(kit)
        doc = runtime.parent / "plugins/openai-primary-runtime/plugins/documents/skills/documents/render_docx.py"
        script = r"""
import ctypes as c
import os, shutil, subprocess, sys, tempfile
from pathlib import Path
from docx import Document
from PIL import Image
from pypdf import PdfReader

user = c.WinDLL('user32')
user.GetThreadDesktop.restype = c.c_void_p
handle = user.GetThreadDesktop(c.WinDLL('kernel32').GetCurrentThreadId())
name = c.create_unicode_buffer(128)
assert user.GetUserObjectInformationW(c.c_void_p(handle), 2, name, c.sizeof(name), None)
assert name.value == %r
kit = Path(%r)
assert Path(shutil.which('soffice.exe')) == kit / 'soffice.exe'
for target in [kit / 'soffice.exe', kit / 'sitecustomize.py', kit.parent / %r / 'program/mergedlo.dll']:
    try:
        with target.open('ab'):
            raise AssertionError('writable runtime')
    except PermissionError:
        pass
with tempfile.TemporaryDirectory() as folder:
    assert Path(folder).parent == Path(os.environ['CODEX_HOME'])
source = Path('sample.docx')
preview = Path('preview')
d = Document()
d.add_heading('Sample title', level=1)
d.add_paragraph('乐读中文排版演练')
d.add_page_break()
table = d.add_table(rows=1, cols=1)
for revision in (17, 42):
    table.cell(0,0).text = 'Revision ' + str(revision)
    d.save(source)
    previous = source.read_bytes()
    result = subprocess.run([sys.executable, '-B', %r, source, '--output_dir', preview,
                             '--emit_pdf', '--dpi', '72'], capture_output=True, timeout=25)
    assert result.returncode == 0 and not result.stderr, result.stderr
    assert source.read_bytes() == previous
    first, second = PdfReader(preview / 'sample.pdf').pages
    assert '乐读中文排版演练' in first.extract_text()
    assert table.cell(0,0).text in second.extract_text()
    pages = sorted(preview.glob('*.png'))
    assert len(pages) == 2
    for page in pages:
        with Image.open(page, formats=['PNG']) as image:
            assert image.size == (612, 792)
            image.verify()
    if revision == 42:
        assert old != pages[1].read_bytes()
    old = pages[1].read_bytes()
Path('verified').write_bytes(b'ok')
"""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "work"
            root.mkdir()
            with container(cli, root) as child:
                self.assertRegex(child.desktop, r"^Ledu-[a-f0-9]{32}$")
                args = child.desktop, str(kit), office.VERSION, str(doc)
                (root / "preview.py").write_text(script % args, encoding="utf8")
                WindowsExecutor()._run(child, "python -B preview.py", root)
            self.assertEqual((root / "verified").read_bytes(), b"ok")
