"""Offline round trips of synthetic task-local materials, with no Office automation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import pymupdf
from PIL import Image

from automation import workbench_design as design
from automation import workbench_execution as execution


class DesignTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "out"
        self.out.mkdir()
        (self.root / "in").mkdir()
        (self.root / "work").mkdir()
        self.pic = self.root / "in/user-1.png"
        Image.new("RGB", (120, 60), "#FFE090").save(self.pic)
        self.model = {
            "width": 640, "height": 480, "background": ["#F6FFFB", "#EBF5EF"],
            "layers": [
                {"type": "image", "src": "in/user-1.png", "x": 0, "y": 0, "w": 640, "h": 160,
                 "fit": "cover", "radius": 8},
                {"type": "rect", "x": 24, "y": 124, "w": 150, "h": 62, "radius": 12,
                 "fill": "#803519", "outline": "#BBC7A5", "stroke": 3},
                {"type": "text", "text": "语文选拔", "x": 40, "y": 220, "w": 560, "h": 90,
                 "font": "kai", "size": 52, "color": "#1B5039", "align": "center"},
                {"type": "line", "points": [[90, 330], [550, 330]], "stroke": 3, "fill": "#677569"},
                {"type": "text", "x": 40, "y": 356, "text": "1–6 年级", "size": 35, "bold": True},
                {"type": "ellipse", "x": 500, "y": 360, "w": 64, "h": 64, "fill": "#000000", "opacity": .5},
                {"type": "polygon", "points": [[10, 440], [45, 460], [20, 466]], "fill": "#559955"},
            ],
        }

    def invoke(self, spec, bad=False):
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", str(Path(design.__file__).resolve())],
            cwd=self.root, env=execution.clean_environment(self.root), capture_output=True,
            input=json.dumps(spec, ensure_ascii=False).encode("utf-8"), timeout=60)
        self.assertEqual(proc.returncode, 2 if bad else 0)
        self.assertEqual(proc.stderr, b"")
        if bad:
            self.assertEqual(proc.stdout, b"")
            return
        return json.loads(proc.stdout)

    def test_presentation_objects_can_be_moved_individually(self):
        from pptx import Presentation
        from pptx.enum.shapes import MSO_SHAPE_TYPE
        picture = {"type": "image", "src": "in/user-1.png", "x": 10, "y": 10, "w": 120, "h": 60}
        spec = {"name": "课堂.pptx", "width": 640, "height": 480, "layers": [
            picture, {**picture, "x": 300}, {"type": "ellipse", "separate": True,
                                            "x": 420, "y": 90, "w": 40, "h": 40}]}
        self.invoke(spec)
        page = Presentation(self.out / "课堂.pptx").slides[0]
        pictures = [s for s in page.shapes if s.shape_type == MSO_SHAPE_TYPE.PICTURE]
        self.assertEqual(len(pictures), 4)  # background, two pictures, one movable marker
        self.assertEqual(pictures[1].width, pictures[2].width)
        self.assertLess(pictures[1].left, pictures[2].left)

    def test_poster_preview_overflow_and_atomic_redraw(self):
        spec = {**self.model, "name": "选拔海报.png"}
        answer = self.invoke(spec)
        self.assertEqual(answer["warnings"], [])
        self.assertTrue(answer["preview"].startswith("work/"))
        for path in (self.out / answer["name"], self.root / answer["preview"]):
            with Image.open(path) as img:
                self.assertEqual(img.size, (640, 480))
                self.assertEqual(img.getpixel((350, 30)), (255, 224, 144))
                self.assertEqual(img.getpixel((80, 145)), (128, 53, 25))
                self.assertNotEqual(img.getpixel((0, 200)), img.getpixel((0, 470)))
        revised = {**spec, "layers": [{"type": "text", "w": 50, "h": 20, "text": "文字越界"}]}
        answer = design.render(self.root, revised)
        self.assertTrue(any("越界" in w for w in answer["warnings"]))
        before = (self.out / answer["name"]).read_bytes()
        self.invoke({**spec, "layers": [{"type": "image", "src": "work/missing.png"}]}, bad=True)
        self.assertEqual((self.out / answer["name"]).read_bytes(), before)
        self.assertEqual(len(list(self.out.iterdir())), 1)

    def test_export_reopen_and_validate_at_both_boundaries(self):
        for ext in ("pdf", "pptx"):
            second = {"background": "#ABCDEF", "layers": [{"text": "第二页", "size": 48}]}
            spec = {"name": "课件." + ext, "width": 640, "height": 480,
                    "pages": [self.model, second], "preview_page": 2}
            result = self.invoke(spec)
            self.assertEqual(result["warnings"], [])
            with Image.open(self.root / result["preview"]) as preview:
                self.assertEqual(preview.convert("RGB").getpixel((5, 5)), (171, 205, 239))
        with pymupdf.open(self.out / "课件.pdf") as doc:
            self.assertEqual(doc.page_count, 2)
            self.assertIn("语文选拔", doc[0].get_text())
            self.assertIn("第二页", doc[1].get_text())
        from pptx import Presentation
        deck = Presentation(self.out / "课件.pptx")
        self.assertEqual(len(deck.slides), 2)
        self.assertIn("语文选拔", [s.text for s in deck.slides[0].shapes if s.has_text_frame])
        rows = [["项目", "人数", "说明"], ["一班", 12, "=1+1"], ["二班", 24, "https://example.invalid/"]]
        self.invoke({"name": "讲义.docx", "blocks": [
            {"type": "title", "text": "乐读"}, {"type": "heading", "text": "分组"},
            {"text": "活动记录", "font": "song", "bold": True}, {"type": "table", "rows": rows},
            {"type": "pagebreak"}, {"type": "image", "src": "in/user-1.png", "width_mm": 100}]})
        from docx import Document
        word = Document(self.out / "讲义.docx")
        self.assertEqual(word.paragraphs[0].text, "乐读")
        self.assertEqual(word.tables[0].cell(1, 1).text, "12")
        self.assertEqual(len(word.inline_shapes), 1)
        self.invoke({"name": "汇总.xlsx", "sheets": [
            {"name": "人数", "rows": rows, "chart": {"type": "column", "category": 1, "value": 2}},
            {"name": "第二表", "rows": rows}]})
        with zipfile.ZipFile(self.out / "汇总.xlsx") as book:
            self.assertIn("xl/charts/chart1.xml", book.namelist())
            self.assertIn("xl/worksheets/sheet2.xml", book.namelist())
            self.assertNotIn(b"<f>", book.read("xl/worksheets/sheet1.xml"))
            self.assertIn(b"=1+1", book.read("xl/sharedStrings.xml"))
            for entry in book.namelist():
                if entry.endswith(".rels"):
                    self.assertNotIn(b'TargetMode="External"', book.read(entry))
        for ext in ("webp", "jpg"):
            design.render(self.root, {**self.model, "name": "单页." + ext})
        files = [p.name for p in self.out.iterdir()]
        _, delivered = execution.collect(self.root, {"content": "已完成", "files": files}, lambda: False)
        self.assertEqual(len(delivered), 6)
        subprocess.run(["node", "--input-type=module", "-e", """
            import {readFileSync,readdirSync} from 'node:fs';
            import {join} from 'node:path';
            import {validateFile} from './functions/api/workbench/_files.js';
            const root = process.argv[1];
            for (const name of readdirSync(root)) {
              const result = await validateFile(new File([readFileSync(join(root,name))],name));
              if (result.error) throw Error(name + ' ' + result.error);
            }
        """, str(self.out)], cwd=Path(__file__).resolve().parents[1], timeout=30, check=True)

    def test_only_explicit_local_aggregates_with_cached_numbers(self):
        rows = [["小组", "人数"], ["甲", 12], ["乙", 13], ["合计", {"op": "SUM", "range": "B2:B3"}]]
        spec = {"name": "分组.xlsx", "sheets": [{"rows": rows}]}
        self.invoke(spec)
        with zipfile.ZipFile(self.out / "分组.xlsx") as book:
            self.assertIn(b"<f>SUM(B2:B3)</f><v>25</v>", book.read("xl/worksheets/sheet1.xml"))
        for op, ref in (("WEBSERVICE", "B2:B3"), ("SUM", "[ref]Sheet!B2:B3"), ("SUM", "B2:B4"),
                        ("COUNT", "B2:B3)+1"), ("MIN", "A2:B3"), ("AVERAGE", "A2:A3")):
            rows[-1][-1] = {"op": op, "range": ref}
            with self.subTest(op=op, ref=ref), self.assertRaises(ValueError):
                design.render(self.root, spec)

    def test_no_external_io_paths_links_or_script_interpreters(self):
        sensitive = self.root / "private.png"
        sensitive.write_bytes(self.pic.read_bytes())
        os.link(sensitive, self.root / "work/linked.png")
        os.link(sensitive, self.out / "linked.png")
        original = sensitive.read_bytes()
        for path in ("work/linked.png", "../private.png", "work/../private.png", "in/..\\private.png",
                     "in/test.png:data.png", str(sensitive), sensitive.as_uri(), "https://example.invalid/a.png",
                     r"\\server\share\file.png", "in/bad.svg"):
            with self.subTest(path=path), self.assertRaises((ValueError, KeyError, execution.TaskError)):
                design.render(self.root, {"name": "result.png", "layers": [{"type": "image", "src": path}]})
        for name in ("linked.png", "../private.png", "C:\\temp\\test.png", "CON.png",
                     "conin$.png", "CONOUT$.pdf", "COM¹.xlsx", "𝕆" * 128 + ".png", "x.exe", "file.html"):
            with self.subTest(name=name), self.assertRaises((ValueError, execution.TaskError)):
                design.render(self.root, {**self.model, "name": name})
        for invalid in ({"width": 8000, "height": 8000}, {"layers": [{"type": "script", "text": "exit()"}]},
                        {"layers": [{"text": "x", "font": "in/user-1.png"}]}):
            with self.assertRaises((KeyError, ValueError)):
                design.render(self.root, {**self.model, "name": "test.png", **invalid})
        self.assertEqual(sensitive.read_bytes(), original)
        self.assertEqual([p.name for p in self.out.iterdir()], ["linked.png"])

    def test_cannot_replace_output_or_work_with_a_junction(self):
        target = self.root / "unrelated"
        target.mkdir()
        for subdir in ("out", "work"):
            folder = self.root / subdir
            folder.rmdir()
            if os.name == "nt":
                import _winapi
                _winapi.CreateJunction(str(target), str(folder))
            else:
                folder.symlink_to(target, target_is_directory=True)
            with self.subTest(subdir=subdir), self.assertRaises(ValueError):
                design.render(self.root, {**self.model, "name": "test.png"})
            self.assertEqual(list(target.iterdir()), [])
            if os.name == "nt":
                folder.rmdir()
            else:
                folder.unlink()
            folder.mkdir()


if __name__ == "__main__":
    unittest.main()
