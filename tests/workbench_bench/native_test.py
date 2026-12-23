"""No login, model or network. Successful pairs use only synthetic metadata in a temporary directory."""
import json
from pathlib import Path
import tempfile
import unittest

from docx import Document
from pptx import Presentation
from xlsxwriter import Workbook

from .native_compare import SIDES, assess, prepare, report, tasks


class NativeComparison(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "run"
        prepare(self.root)
        self.tasks = {t["id"]: t for t in json.loads((self.root / "tasks.json").read_text("utf-8"))}

    def record(self, side, n=54, **data):
        folder = self.root / side / str(n)
        item = self.tasks[n]
        row = dict(id=n, source=side, status="completed", files=[], model="gpt-6.2-sol", effort="medium",
                   inputSha256=item["inputSha256"], clock="submit-download",
                   previous=item["previous"], downloadedMs=220, firstVisibleMs=110)
        row.update(data)
        (folder / "done.json").write_text(json.dumps(row), "utf-8")
        (folder / "回复.md").write_text("总数51。private-body", "utf-8")
        return folder

    def result(self, n=54):
        return next(row for row in report(self.root)["rows"] if row["id"] == n)

    def test_prepare_missing_and_no_overwrite(self):
        with self.assertRaises(FileExistsError):
            prepare(self.root)
        self.assertEqual(set(self.tasks), set(range(51, 72)))
        self.assertFalse(any("review" in task or "exact" in task for task in self.tasks.values()))
        self.assertEqual(report(self.root)["paired"], 0)
        self.assertEqual(self.result()["desktop"]["status"], "missing")

    def test_pair_tool_sanitization_and_time_scope(self):
        self.record("desktop")
        p = self.record("native", downloadedMs=210, files=[dict(name="answer.txt", size=8)], events=[
            dict(event="tool_done", name="commandExecution", status="completed", elapsed=19, command="private"),
            dict(event="tool_done", name="private", status="private", elapsed="private"),
        ])
        (p / "answer.txt").write_bytes(b"11\n23\n17")
        row = self.result()
        self.assertTrue(row["paired"])
        self.assertEqual(row["deltaTotalMs"], -10)
        self.assertEqual(row["deltaFirstVisibleMs"], 0)
        self.assertEqual(row["native"]["tools"][0]["elapsed"], 19)
        self.assertTrue(all(row["native"]["checks"].values()))
        self.assertIsNone(row["desktop"]["tools"])
        self.assertIsNone(row["desktop"]["checks"]["toolCompleted"])
        self.assertIsNone(row["desktop"]["ratings"]["内容"])
        self.assertNotIn("private", json.dumps(row))
        self.record("desktop", clock="turn")
        self.assertNotIn("deltaTotalMs", self.result())
        self.record("desktop", firstVisibleMs=None)
        self.assertNotIn("deltaFirstVisibleMs", self.result())

    def test_reject_unverified_pairs(self):
        self.record("native")
        for fields in [dict(source="codex"), dict(source="fixture"), dict(model=None), dict(status="timeout"),
                       dict(effort="high"), dict(inputSha256="x"), dict(files=[dict(name="missing.txt", size=8)])]:
            with self.subTest(fields=fields):
                self.record("desktop", **fields)
                self.assertFalse(self.result()["paired"])
        self.record("desktop", files=[dict(name="../escape.txt", size=9)])
        with self.assertRaises(ValueError):
            self.result()
        self.record("desktop", firstVisibleMs=300)
        with self.assertRaises(ValueError):
            self.result()

    def test_chain_requires_verified_predecessors_and_restart(self):
        for side in SIDES:
            self.record(side, 71, restarted=True)
        self.assertFalse(self.result(71)["paired"])
        for side in SIDES:
            for n in range(58, 71):
                self.record(side, n)
        self.assertTrue(self.result(71)["paired"])
        self.record("desktop", 71)
        self.assertFalse(self.result(71)["paired"])
        self.record("desktop", 71, restarted=True)
        self.record("native", 62, previous=None)
        self.assertFalse(self.result(71)["paired"])

    def test_recheck_preserves_first_failure_and_verifies_hashes(self):
        self.record("desktop", 51)
        self.record("native", 51, status="failed")
        original = self.root
        self.root = original.parent / "second"
        prepare(self.root)
        self.record("native", 51)
        row = report(original, office_recheck=self.root)["rows"][0]
        self.assertTrue(row["paired"])
        self.assertEqual(row["nativeFirstAttempt"]["status"], "failed")
        folder = self.record("native", 54, files=[dict(name="new.txt", size=1, sha256="0"*64)])
        (folder / "new.txt").write_bytes(b"x")
        self.assertIn("成品指纹不一致", self.result()["native"]["excluded"])
        with self.assertRaises(ValueError):
            report(self.root, office_recheck=self.root)

    def test_office_content_and_structure(self):
        text = "西馆 48 人 384 元"
        doc = Document()
        doc.add_table(rows=1, cols=1).cell(0, 0).text = text
        doc.save(self.root / "a.docx")
        slides = Presentation()
        for _ in range(4):
            slides.slides.add_slide(slides.slide_layouts[0]).shapes.title.text = text
        slides.save(self.root / "b.pptx")
        with Workbook(self.root / "c.xlsx") as book:
            sheet = book.add_worksheet("一")
            book.add_worksheet("二")
            sheet.write("A1", "西馆")
            sheet.write("A2", 48)
            sheet.write_formula("A3", "=A2*8", None, 384)
            chart = book.add_chart({"type": "column"})
            chart.add_series({"values": "=一!$A$2:$A$3"})
            sheet.insert_chart("E2", chart)
        files = [self.root / f for f in ("a.docx", "b.pptx", "c.xlsx")]
        checks = assess(tasks()[2], "", files)["checks"]
        self.assertFalse(checks.pop("formats"))  # missing PDF
        self.assertTrue(all(checks.values()), checks)
        self.assertIn("chart", checks)
        self.assertIn("fourTextSlides", checks)
        self.assertIn("wordTable", checks)
        self.assertFalse(assess(tasks()[0], "", files)["checks"]["docx"])
