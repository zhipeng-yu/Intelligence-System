"""Offline Word revisions, using synthetic documents and no Office process."""
import io
from pathlib import Path
import tempfile
import unittest
import zipfile

from docx import Document
from docx.shared import Mm
from PIL import Image

from automation.workbench_revise import MAIN, revise_word


class WordRevisionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "source.docx"
        doc = Document()
        doc.add_heading("校园活动", level=1)
        p = doc.add_paragraph()
        p.add_run("地点在东").bold = True
        p.add_run("楼，东楼见。").italic = True
        p.add_run("带书\t入场\n签到")
        table = doc.add_table(rows=1, cols=2)
        table.cell(0, 0).text = "入口"
        table.cell(0, 1).text = "东楼及西楼"
        pic = io.BytesIO()
        Image.new("RGB", (50, 40), "#F08142").save(pic, format="PNG")
        doc.add_picture(pic, width=Mm(20))
        doc.sections[0].header.paragraphs[0].text = "保留的页眉"
        doc.save(self.path)

    def test_all_matches_use_original_text_and_preserve_other_parts(self):
        before = self.path.read_bytes()
        target = io.BytesIO()
        count = revise_word(self.path, [{"from": "东楼", "to": "西楼"},
                                       {"from": "西楼", "to": "图书馆"},
                                       {"from": "带书", "to": " 带纸 & 笔 <选用> "}], target)
        self.assertEqual(count, 5)
        self.assertEqual(self.path.read_bytes(), before)
        doc = Document(target)
        self.assertEqual(doc.paragraphs[0].text, "校园活动")
        self.assertEqual(doc.paragraphs[0].style.name, "Heading 1")
        p = doc.paragraphs[1]
        self.assertEqual(p.text, "地点在西楼，西楼见。 带纸 & 笔 <选用> \t入场\n签到")
        self.assertTrue(p.runs[0].bold)
        self.assertTrue(p.runs[1].italic)
        self.assertEqual(p.runs[0].text, "地点在西")
        self.assertEqual(doc.tables[0].cell(0, 1).text, "西楼及图书馆")
        self.assertEqual(doc.inline_shapes[0].width, Mm(20))
        with zipfile.ZipFile(self.path) as original, zipfile.ZipFile(target) as result:
            self.assertEqual(original.namelist(), result.namelist())
            for name in result.namelist():
                if name != MAIN:
                    self.assertEqual(original.read(name), result.read(name))
            self.assertIn(b'xml:space="preserve"', result.read(MAIN))

    def test_delete_and_grow_across_runs(self):
        for replacement in ("", "南面第一教学楼"):
            with self.subTest(replacement=replacement):
                target = io.BytesIO()
                self.assertEqual(revise_word(self.path, [{"from": "东楼", "to": replacement}], target), 3)
                self.assertTrue(Document(target).paragraphs[1].text.startswith(f"地点在{replacement}，{replacement}见。"))

    def test_invalid_or_incomplete_requests_write_nothing(self):
        valid = {"from": "东楼", "to": "北楼"}
        for changes in ([], [valid, valid], [valid, {"from": "新地点", "to": "某处"}],
                        [{"from": "带书入场", "to": "X"}], [{"from": "入口东楼", "to": "X"}],
                        [{"from": "", "to": "X"}], [{"from": "东楼", "to": 1}],
                        [{"from": "东楼", "to": "A\nB"}], [None], [{"from": "东楼"}]):
            target = io.BytesIO()
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                revise_word(self.path, changes, target)
            self.assertEqual(target.getvalue(), b"")

    def test_unsafe_attachments_and_relationships_are_rejected_before_copying(self):
        with zipfile.ZipFile(self.path) as source:
            parts = {name: source.read(name) for name in source.namelist()}
        rel = "word/_rels/document.xml.rels"
        for name, content in (
                ("word/vbaProject.bin", b"test"), ("../invalid.xml", b"test"),
                ("[Content_Types].xml", parts["[Content_Types].xml"].replace(b"document.main", b"macroEnabled.main")),
                (rel, parts[rel].replace(b'Target="styles.xml"', b'TargetMode="External" Target="https://example.invalid/"')),
                (rel, parts[rel].replace(b'Target="styles.xml"', b'Target="file:///other.xml"')),
                (rel, b'<!DOCTYPE x><x/>'),
                (MAIN, b"<invalid>"),
                (MAIN, parts[MAIN].replace(b"<w:body>", b"<w:body><w:fldSimple/>"))):
            with zipfile.ZipFile(self.path, "w") as archive:
                for item, data in {**parts, name: content}.items():
                    archive.writestr(item, data)
            target = io.BytesIO()
            with self.subTest(name=name), self.assertRaises(ValueError):
                revise_word(self.path, [{"from": "东楼", "to": "北楼"}], target)
            self.assertEqual(target.getvalue(), b"")
