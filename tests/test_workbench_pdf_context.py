"""Synthetic workbench PDFs, including long handouts, scans and pasted figures."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
import zipfile

import pymupdf as pdf
from PIL import Image

from automation.workbench_desktop import material
from automation.workbench_execution import TaskError
from automation.workbench_materials import MAX_CHARS, MAX_IMAGES, PDF_BATCH_CHARS
from automation.workbench_tools import Tools


class PdfContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for folder in ("in", "out", "work"):
            (self.root / folder).mkdir()
        stream = io.BytesIO()
        Image.new("RGB", (12, 12), "green").save(stream, "PNG")
        self.picture = stream.getvalue()

    def document(self, count, *, scans=(), figures=False, body="", encrypted=False):
        with pdf.open() as doc:
            xref = 0
            for n in range(1, count + 1):
                page = doc.new_page(width=600, height=900)
                if n not in scans:
                    page.insert_text((10, 25), f"SOURCE-{n:04d}\n" + body, fontsize=3, fontname="cour")
                if figures or n in scans:
                    xref = page.insert_image(pdf.Rect(35, 40, 85, 90), stream=self.picture, xref=xref)
            if encrypted:
                return doc.tobytes(encryption=pdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="reader")
            return doc.tobytes(deflate=True)

    def extract(self, *files):
        records = []
        for i, (name, data) in enumerate(files, 1):
            path = f"in/user-{i}{Path(name).suffix}"
            (self.root / path).write_bytes(data)
            records.append({"name": name, "path": path})
        response = material(self.root, "extract", lambda: False, messages=[
            {"role": "user", "content": "备课", "files": records}])
        message = response["messages"][0]
        return message, [f["material"] for f in message["files"]], response["images"]

    def batch(self, **opts):
        return material(self.root, "pdf_text", lambda: False, **{"path": "in/user-1.pdf", **opts})

    def test_repeated_logos_keep_all_text_and_representative_pages(self):
        message, (text,), images = self.extract(("讲义.pdf", self.document(160, figures=True)))
        self.assertIn("共 160 页", text)
        self.assertIn("未标图号", text)
        self.assertTrue(message["partial_context"])
        self.assertEqual(re.findall(r"SOURCE-(\d+)", text), [f"{n:04d}" for n in range(1, 161)])
        sampled = [int(x) for x in re.findall(r"第(\d+)页 图", text)]
        self.assertEqual((sampled[0], sampled[-1]), (1, 160))
        self.assertTrue(any(60 < n < 100 for n in sampled))
        self.assertEqual(len(images), len(sampled))
        self.assertLessEqual(len(images), MAX_IMAGES)

    def test_scans_are_distinguished_from_text_and_can_be_inspected(self):
        message, (text,), images = self.extract(("扫描.pdf", self.document(64, scans=range(1, 65))))
        self.assertLess(len(images), 64)
        self.assertEqual(text.count("无可提取文字"), 64)
        self.assertTrue(message["partial_context"])
        missing = int(re.search(r"第(\d+)页\n（无可提取文字", text)[1])
        batch = self.batch(start=missing, count=2)
        self.assertEqual(batch["empty_pages"], [missing, missing + 1])
        self.assertNotIn("images", batch)
        result = material(self.root, "inspect", lambda: False, path="in/user-1.pdf", page=missing)
        self.assertIn(f"第 {missing}/64 页", result["text"])
        self.assertTrue(result["images"][0].startswith("data:image/jpeg;base64,"))

    def test_mixed_document_reserves_slots_for_photos_and_other_handouts(self):
        first = self.document(64, figures=True, scans=(22, 57))
        second = self.document(90, figures=True)
        message, files, images = self.extract(("前.pdf", first), ("照片.png", self.picture), ("后.pdf", second))
        self.assertLessEqual(len(images), MAX_IMAGES)
        self.assertTrue(message["partial_context"])
        self.assertIn("第22页 图", files[0])
        self.assertIn("第57页 图", files[0])
        self.assertIn("SOURCE-0064", files[0])
        self.assertIn("第90页 图", files[2])
        self.assertIn("SOURCE-0090", files[2])
        numbers = [int(i) for item in files for i in re.findall(r"图(\d+)", item)]
        self.assertEqual(sorted(numbers), list(range(1, len(images) + 1)))

    def test_long_text_has_explicit_gaps_and_batch_continuation(self):
        data = self.document(105, body="ABCDEFGH" * 20 + ("\n" + "X" * 160) * 9)
        message, (text, note), images = self.extract(("课本.pdf", data), ("笔记.txt", "核对后文".encode()))
        self.assertTrue(message["partial_context"])
        self.assertEqual(note, "核对后文")
        self.assertEqual(images, [])
        self.assertLessEqual(len(text) + len(note), MAX_CHARS)
        missing = int(re.search(r"第(\d+)至105页尚未读取", text)[1])
        self.assertIn(f"SOURCE-{missing - 1:04d}", text)
        self.assertNotIn(f"SOURCE-{missing:04d}", text)
        pages = []
        start = 1
        while start is not None:
            batch = self.batch(start=start, count=50)
            self.assertEqual(batch["page_count"], 105)
            self.assertEqual(batch["start"], start)
            self.assertLessEqual(len(batch["text"]), PDF_BATCH_CHARS)
            self.assertLess(batch["end"] - start + 1, 50)
            self.assertEqual(batch["next_offset"], 0)
            numbers = [int(i) for i in re.findall(r"SOURCE-(\d+)", batch["text"])]
            self.assertEqual(numbers, list(range(start, batch["end"] + 1)))
            pages.extend(numbers)
            start = batch["next_page"]
            self.assertEqual(batch["truncated"], start is not None)
            if start is not None:
                self.assertEqual(start, batch["end"] + 1)
        self.assertEqual(pages, list(range(1, 106)))

    def test_shorter_files_return_their_unused_budget(self):
        long = self.document(65, body=("X" * 155 + "\n") * 9)
        message, (text, other), images = self.extract(("课本.pdf", long), ("说明.pdf", self.document(6)))
        self.assertNotIn("partial_context", message)
        self.assertIn("SOURCE-0065", text)
        self.assertIn("SOURCE-0006", other)
        self.assertEqual(images, [])

    def test_page_limit_and_lossless_oversize_page(self):
        path = self.root / "in/user-1.pdf"
        path.write_bytes(self.document(51))
        batch = self.batch(start=1, count=50)
        self.assertEqual((batch["end"], batch["next_page"], batch["truncated"]), (50, 51, True))
        self.assertNotIn("SOURCE-0051", batch["text"])
        path.write_bytes(self.document(1, body="\n".join(f"{n:03d} " + "X" * 221 for n in range(180))))
        with pdf.open(path) as doc:
            original = doc[0].get_text(sort=True)
        first = self.batch()
        self.assertEqual(first["next_page"], 1)
        self.assertGreater(first["next_offset"], 0)
        self.assertEqual(len(first["text"]), PDF_BATCH_CHARS)
        tools = Tools(self.root, lambda: False)
        response = tools.dispatch("pdf_text", {"path": "in/user-1.pdf", "count": 1,
                                                "start": first["next_page"], "offset": first["next_offset"]})
        self.assertTrue(response["success"])
        last = json.loads(response["contentItems"][0]["text"])
        self.assertIsNone(last["next_page"])
        self.assertFalse(last["truncated"])
        self.assertEqual(first["text"].removeprefix("第1页\n") + last["text"].removeprefix("第1页\n"), original)

    def test_pdf_in_zip_keeps_page_numbers_without_unpacking(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w") as book:
            book.writestr("unit/lesson.pdf", self.document(40, figures=True))
        message, (text,), images = self.extract(("课程.zip", stream.getvalue()))
        self.assertTrue(message["partial_context"])
        self.assertIn("unit/lesson.pdf", text)
        self.assertIn("SOURCE-0040", text)
        self.assertIn("第40页 图", text)
        self.assertGreater(len(images), 1)
        self.assertEqual(list((self.root / "work").iterdir()), [])

    def test_batch_guards_and_task_isolation(self):
        path = self.root / "in/user-1.pdf"
        data = self.document(1)
        path.write_bytes(data)
        (self.root / "work/fake.txt").write_bytes(data)
        (self.root / "out/secret.pdf").write_bytes(self.document(1, encrypted=True))
        for args in ({"count": 0}, {"count": 51}, {"count": True}, {"start": 0}, {"start": 2},
                     {"start": "1"}, {"offset": -1}, {"offset": 4000}, {"offset": 1.0},
                     {"path": str(path)}, {"path": "in/../in/user-1.pdf"}, {"path": "in//user-1.pdf"},
                     {"path": r"in\user-1.pdf"}, {"path": "work/fake.txt"}, {"path": "out/secret.pdf"}):
            with self.subTest(args=args), self.assertRaises(TaskError):
                self.batch(**args)
        os.link(path, self.root / "work/link.pdf")
        with self.assertRaises(TaskError):
            self.batch(path="work/link.pdf")
        folder = self.root / "out"
        (folder / "secret.pdf").unlink()
        folder.rmdir()
        outside = self.root / "elsewhere"
        outside.mkdir()
        (outside / "other.pdf").write_bytes(data)
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(outside), str(folder))
        else:
            folder.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(TaskError):
            self.batch(path="out/other.pdf")


if __name__ == "__main__":
    unittest.main()
