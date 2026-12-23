"""Synthetic inputs only. Exercise the same isolated reader as Desktop.execute."""
import io
import re
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

import pymupdf as pdf
from docx import Document
from PIL import Image

from automation import workbench_desktop as desktop
from automation import workbench_execution as execution
from automation import workbench_materials as materials
from automation.workbench_materials import MAX_CHARS, requested_pages


def picture(color):
    stream = io.BytesIO()
    Image.new("RGB", (90, 60), color).save(stream, "PNG")
    return stream.getvalue()


def handout(scans=()):
    image = picture("blue")
    with pdf.open() as doc:
        for n in range(1, 105):
            page = doc.new_page()
            if n not in scans:
                page.insert_text((20, 40), f"ROW-{n:03d}\n" + ("X" * 70 + "\n") * 20)
            page.insert_image(pdf.Rect(50, 500, 140, 560), stream=image)
        return doc.tobytes(deflate=True)


def workbook(color):
    stream = io.BytesIO()
    doc = Document()
    source = picture(color)
    for n in range(36):
        doc.add_paragraph(f"ROW-{n:03d}")
        doc.add_picture(io.BytesIO(source))
    doc.save(stream)
    return stream.getvalue()


class WorkbenchInputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name in ("in", "out"):
            (self.root / name).mkdir()

    def messages(self, prompt, *inputs):
        files = []
        for i, (name, data) in enumerate(inputs, 1):
            path = f"in/user-{i}{Path(name).suffix}"
            (self.root / path).write_bytes(data)
            files.append({"name": name, "path": path})
        return [{"role": "user", "content": prompt, "files": files}]

    def read(self, prompt, *inputs):
        return desktop.material(self.root, "prepare", lambda: False, messages=self.messages(prompt, *inputs))

    def test_numbered_groups_and_conservative_fallbacks(self):
        self.assertEqual(requested_pages("第 12 页。第92至95页正文。第101页图片", 104),
                         ([12, 92, 93, 94, 95, 101], {101}))
        self.assertEqual(requested_pages("第7页和16页的图，第7页与第8页的表", 40),
                         ([7, 8, 16], {7, 8, 16}))
        self.assertEqual(requested_pages("查第8页到第10页和第4页", 10), ([4, 8, 9, 10], set()))
        for request in ("整份材料含第7页", "通读全文并展开第7页", "第3页至末页", "第2页起",
                        "第2页到第999999页", "第42至20页", "第1至17页", "第0页", "第16、108页",
                        "做三页课件，第1页放问题，第2页写答案", "制作3页Word，第1页讲义，第2页习题",
                        "第1页为封面，第2页为目录", "第4章有123页，图5-8"):
            with self.subTest(request=request):
                self.assertFalse(requested_pages(request, 104)[0])
        self.assertFalse(requested_pages("第3页", 4)[0])

    def test_late_text_scan_and_explicit_figure_keep_real_page_numbers_and_pixels(self):
        result = self.read("第12页和第92至95页正文。核对第101页的图片。", ("图文.pdf", handout({93})))
        message = result["messages"][0]
        text = message["files"][0]["material"]
        self.assertTrue(message["partial_context"])
        self.assertIn("其余页尚未读取", text)
        self.assertEqual(re.findall(r"ROW-(\d+)", text), ["012", "092", "094", "095", "101"])
        self.assertIn("第93页 图1\n（无可提取文字）", text)
        self.assertIn("第101页 图2", text)
        self.assertEqual(len(result["images"]), 2)
        for index, page in enumerate((93, 101)):
            exact = desktop.material(self.root, "inspect", lambda: False, path="in/user-1.pdf", page=page)
            self.assertEqual(result["images"][index], exact["images"][0])
        extra = desktop.material(self.root, "pdf_text", lambda: False, path="in/user-1.pdf", start=102, count=3)
        self.assertIn("ROW-104", extra["text"])

    def test_multiple_pdfs_do_not_assume_the_same_target(self):
        source = handout()
        result = self.read("第60页正文", ("1.pdf", source), ("2.pdf", source))
        for item in result["messages"][0]["files"]:
            self.assertIn("ROW-001", item["material"])
            self.assertIn("至104页尚未读取", item["material"])

    def test_font_resources_are_released_between_batches_and_before_preview(self):
        # A small synthetic book exercises the same close/reopen boundaries
        # without requiring a large book or exhausting the test machine.
        path = self.root / "in/user-1.pdf"
        path.write_bytes(handout())
        original = pdf.open
        for source in (path, io.BytesIO(path.read_bytes())):
            handles = []

            def tracked_open(**options):
                self.assertTrue(all(d.is_closed for d in handles))
                handles.append(original(**options))
                return handles[-1]

            with patch.object(pdf, "open", side_effect=tracked_open), materials.open_pdf(source) as reader:
                for n in range(1, 51):
                    self.assertIn(f"ROW-{n:03d}", reader.page(n).get_text())
                self.assertEqual(len(handles), 3)
                self.assertTrue(materials.pdf_preview(reader.page(1)))
            self.assertTrue(all(d.is_closed for d in handles))

    def test_retry_keeps_book_scope_and_page_hints_without_rewriting_history(self):
        with pdf.open() as doc:
            for n in range(1, 66):
                doc.new_page().insert_text((20, 40), f"ROW-{n:03d}")
            doc.set_toc([[1, "山林", 11], [2, "第一章", 12], [2, "第二章", 36], [1, "田野", 55]])
            source = doc.tobytes()
        for prompt, pages in (("精读《山林》", range(11, 55)), ("查看第49页", [49])):
            messages = self.messages(prompt, ("合订本.pdf", source))
            for _ in range(2):
                messages.extend([{"role": "assistant", "content": "第9页", "files": []},
                                 {"role": "user", "content": "请按上一条要求重新处理，沿用当时的附件。", "files": []}])
            result = desktop.material(self.root, "prepare", lambda: False, messages=messages)
            self.assertEqual(result["messages"][-1], messages[-1])
            text = result["messages"][0]["files"][0]["material"]
            self.assertEqual(re.findall(r"ROW-(\d+)", text), [f"{n:03d}" for n in pages])
            messages.append({"role": "user", "content": "另查第60页", "files": []})
            changed = desktop.material(self.root, "prepare", lambda: False, messages=messages)
            self.assertEqual(re.findall(r"ROW-(\d+)", changed["messages"][0]["files"][0]["material"]), ["060"])

    def test_memory_failures_never_skip_validation_or_start_inference(self):
        for error in (MemoryError(), RuntimeError("code=2: realloc (1024 bytes) failed")):
            with patch.object(materials.Materials, "extract", side_effect=error):
                self.assertEqual(materials.prepare_materials([]), {"memory_error": True})
        with patch.object(materials.Materials, "extract", side_effect=RuntimeError("invalid PDF")):
            with self.assertRaises(RuntimeError):
                materials.prepare_materials([])
        messages = self.messages("读附件", ("说明.txt", b"abc"))
        with patch.object(desktop, "installed_cli", return_value=Path(__file__)):
            app = desktop.Desktop()
        app.catalog = [dict(id="fake", is_default=True, default_effort="medium", efforts=["medium"])]
        with patch.object(desktop, "communicate", return_value=b'{"memory_error":true}'), \
             patch.object(app, "invoke", side_effect=AssertionError), \
             self.assertRaisesRegex(execution.TaskError, "内存不足"):
            app.execute(self.root, messages, lambda: False)

    def test_scans_with_page_numbers_are_not_hidden_by_a_separate_figure_request(self):
        with pdf.open() as doc:
            for n in range(1, 10):
                page = doc.new_page()
                page.insert_text((10, 20), str(n))
                page.insert_image(pdf.Rect(20, 40, 580, 760), stream=picture("green"))
            result = self.read("第7页的数是多少？并检查第9页的图。", ("标页扫描.pdf", doc.tobytes()))
        self.assertEqual(len(result["images"]), 2)
        text = result["messages"][0]["files"][0]["material"]
        self.assertIn("第7页 图1", text)
        self.assertIn("第9页 图2", text)

    def test_same_media_part_reused_only_inside_its_package(self):
        result = self.read("核对两份资料", ("1.docx", workbook("red")), ("2.docx", workbook("green")))
        self.assertEqual(len(result["images"]), 2)
        self.assertNotEqual(*result["images"])
        for i, item in enumerate(result["messages"][0]["files"], 1):
            self.assertIn("ROW-035", item["material"])
            self.assertEqual(item["material"].count(f"图{i}"), 36)
        again = desktop.material(self.root, "inspect", lambda: False, path="in/user-2.docx")
        self.assertEqual(again["images"], result["images"][1:])

    def test_all_inputs_validated_before_capacity_fallback(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as book:
            book.writestr("../outside.txt", b"invalid")
        for name, invalid in (("unsafe.zip", archive.getvalue()), ("corrupt.pdf", b"%PDF-"),
                              ("invalid.txt", b"x\0"), ("bad.png", b"not a photo")):
            with self.subTest(name=name), self.assertRaisesRegex(execution.TaskError, execution.INPUT_ERROR):
                self.read("长" * MAX_CHARS, ("正常.txt", b"abc"), (name, invalid))
        with self.assertRaisesRegex(execution.TaskError, desktop.CAPACITY_ERROR):
            self.read("长" * MAX_CHARS, ("正常.txt", b"abc"))
        with self.assertRaises(execution.Cancelled):
            desktop.material(self.root, "prepare", lambda: True, messages=[])

    def test_desktop_uses_one_isolated_reader_and_preserves_original_paths(self):
        requests = self.messages("核对", ("说明.txt", b"abc"))
        with patch.object(desktop, "installed_cli", return_value=Path(__file__)):
            app = desktop.Desktop()
        app.catalog = [dict(id="fake", is_default=True, default_effort="medium", efforts=["medium"])]
        with patch.object(app, "invoke", return_value={"reply": {"content": "ok"}}) as invoke, \
             patch.object(desktop, "communicate", wraps=execution.communicate) as reader, \
             patch.object(desktop, "helper", side_effect=AssertionError):
            app.execute(self.root, requests, lambda: False)
        reader.assert_called_once()
        self.assertIn("-I", reader.call_args.args[1])
        self.assertIsNone(reader.call_args.kwargs["capacity_error"])
        data = invoke.call_args.args[3]
        self.assertEqual(data["messages"][0]["files"][0],
                         {"path": "in/user-1.txt", "name": "说明.txt", "material": "abc"})
        self.assertNotIn("material", requests[0]["files"][0])


if __name__ == "__main__":
    unittest.main()
