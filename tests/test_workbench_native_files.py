"""Offline native attachment selection and handoff to the worker."""
import os
from pathlib import Path
import tempfile
import unittest
import zipfile
from unittest.mock import patch

from PIL import Image
import pymupdf

from automation import workbench_execution as execution
from automation import workbench_native_files as native
from automation.workbench_workspace import restore, save_workspace


class NativeAttachments(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.task = Path(temp.name).resolve()
        self.root = self.task / "turn"
        self.dest = self.task / "out"
        self.dest.mkdir()
        for sub in ("in", "out", "images"):
            (self.root / sub).mkdir(parents=True)

    def png(self, path):
        Image.new("RGB", (160, 90), "green").save(path)
        return path

    def submit(self, answer, images=()):
        content, files = native.collect(self.root, answer, images, destination=self.dest)
        reply = {"content": content, "files": [f.name for f in files]}
        return execution.collect(self.task, reply, lambda: False)

    def test_official_output_citation_without_markdown(self):
        (self.root / "out" / "教学.txt").write_text("test")
        text, files = native.collect(self.root, '课程\n:codex-file-citation{path="in/original.pdf" purpose="source"}\n'
                                     ':codex-file-citation{path="out/教学.txt" purpose="output"}', [])
        self.assertEqual(text, "课程\n\n[教学.txt](教学.txt)")
        self.assertEqual([f.name for f in files], ["教学.txt"])
        self.assertEqual(native.collect(self.root, ':codex-file-citation{path="../escape.txt" purpose="output"}', [])[1], [])

    def test_native_office_pdf_and_picture_links_through_worker(self):
        import docx
        import pptx
        import xlsxwriter

        word = self.root / "out" / "讲稿 (2).docx"
        document = docx.Document()
        document.add_paragraph("第二课")
        document.save(word)
        tables = self.root / "表 格.xlsx"
        with xlsxwriter.Workbook(tables) as book:
            sheet = book.add_worksheet()
            sheet.write(0, 0, "座位")
        slides = self.root / "课件.pptx"
        deck = pptx.Presentation()
        deck.slides.add_slide(deck.slide_layouts[0]).shapes.title.text = "活动"
        deck.save(slides)
        pdf = self.root / "out" / "练习.pdf"
        with pymupdf.open() as pages:
            pages.new_page()
            pages.save(pdf)
        image = self.png(self.root / "images" / "图.png")
        draft = self.png(self.root / "images" / "初稿.png")
        (self.root / "out" / "草稿.txt").write_text("草稿", encoding="utf-8")
        text, files = self.submit(
            f"[讲稿](<{word}>) [表](sandbox:/mnt/data/表%20格.xlsx)\n"
            f"[课件]({slides.as_uri()}) [练习](./out/练习.pdf?view=fit#page=2) [再次下载](练习.pdf#page=0)\n"
            "![插图](images/图.png)\n[网页](https://example.org/1)", [draft, image])
        self.assertEqual(text, "[讲稿](讲稿 （2）.docx) [表](表 格.xlsx)\n"
                               "[课件](课件.pptx) [练习](练习.pdf#page=2) [再次下载](练习.pdf)\n"
                               "![插图](图.png)\n[网页](https://example.org/1)")
        self.assertEqual([f.path.read_bytes() for f in files],
                         [p.read_bytes() for p in (word, tables, slides, pdf, image)])
        self.assertTrue(all(f.path.parent == self.dest for f in files))

    def test_native_receipts_survive_unrelated_invalid_and_valid_links(self):
        good = self.png(self.root / "images" / "生成图片-1.png")
        (self.root / "out" / "note.txt").write_text("OK")
        text, selected = native.collect(self.root, "[笔记](out/note.txt) [缺失](bad.txt)", [good],
                                        before={}, destination=self.dest)
        self.assertEqual([p.name for p in selected], ["note.txt",good.name])
        self.assertIn("[笔记](note.txt)",text)

    def test_image_receipt_and_empty_answer(self):
        pic = self.png(self.root / "images" / "本轮.png")
        self.png(self.root / "images" / "中间图.png")
        text, files = self.submit("", [pic])
        self.assertEqual(text, "")
        self.assertEqual([f.path.name for f in files], [pic.name])
        self.assertEqual(native.collect(self.root, "图片", [self.png(self.task / "别处.png")]), ("图片", []))

    def test_sandbox_filenames_bind_to_output_or_exact_image_receipt(self):
        pic = self.png(self.root / "images" / "海报.png")
        (self.root / "out" / "讲稿.md").write_bytes(b"content")
        links = '![图](海报.png)\n[下载](sandbox:/mnt/data/讲稿.md "可编辑")'
        self.assertEqual([p.name for p in native.collect(self.root, links, [])[1]], ["讲稿.md"])
        text, files = self.submit(links, [pic])
        self.assertEqual(text, '![图](海报.png)\n[下载](讲稿.md)')
        self.assertEqual([f.path.name for f in files], ["海报.png", "讲稿.md"])

    def test_powershell_virtual_drive_is_limited_to_the_current_workspace(self):
        (self.root / "out" / "作业.txt").write_bytes(b"complete")
        (self.task / "elsewhere.txt").write_bytes(b"private")
        for path in (r"Workspace:\..\elsewhere.txt", "workspace:/%2e%2e/elsewhere.txt"):
            self.assertEqual(self.submit(f"[越界]({path})")[1], [])
        text, files = self.submit(r"[作业](Workspace:\out\作业.txt) [再次下载](workspace:/out/作业.txt)")
        self.assertEqual(text, "[作业](作业.txt) [再次下载](作业.txt)")
        self.assertEqual([f.path.name for f in files], ["作业.txt"])

    def test_no_link_never_selects_temporary_spreadsheets_or_an_output_folder(self):
        import xlsxwriter
        with xlsxwriter.Workbook(self.root / "data.xlsx") as book:
            book.add_worksheet().write(0, 0, 42)
        (self.root / "out" / "result.csv").write_bytes(b"result,42\n")
        self.png(self.root / "final.png")
        generated = self.png(self.root / "images" / "本轮.png")
        self.assertEqual(native.collect(self.root, "已算出结果", []), ("已算出结果", []))
        with self.assertRaises(execution.TaskError):
            self.submit(" ")
        text, files = self.submit("已算出结果", [generated])
        self.assertEqual(text, "已算出结果")
        self.assertEqual([f.path.name for f in files], ["本轮.png"])

    def test_cross_turn_explicit_selection_can_include_previous_and_changed_files(self):
        import docx

        doc = docx.Document()
        doc.add_paragraph("一次活动")
        doc.save(self.root / "讲稿.docx")
        (self.root / "out" / "表.csv").write_bytes(b"a,1\n")
        self.png(self.root / "images" / "海报.png")

        saved, current = self.task / "saved", self.task / "next"
        save_workspace(self.root, saved, lambda: False)
        baseline = restore(saved, current, lambda: False)
        self.assertEqual(native.collect(current, "沿用原稿", [], baseline=baseline)[1], [])
        table = current / "out" / "表.csv"
        table.write_bytes(b"a,2\n")
        self.assertEqual(native.collect(current, "更新完成", [], baseline=baseline)[1], [])
        links = "[再发一次](讲稿.docx) [新表](out/表.csv)\n![旧图](海报.png)"
        _, files = native.collect(current, links, [], baseline=baseline)
        self.assertEqual(files, [current / "讲稿.docx", table, current / "images" / "海报.png"])
        self.assertEqual((saved / "out" / "表.csv").read_bytes(), b"a,1\n")

    def test_explicit_drafts_previews_and_version_order_without_any_out_folder(self):
        (self.root / "out").rmdir()
        for name in ("草稿-v1.pdf", "草稿-v2.pdf", "定稿.pdf"):
            with pymupdf.open() as doc:
                doc.new_page()
                doc.save(self.root / name)
        self.png(self.root / "预览-preview.png")
        receipt = self.png(self.root / "images" / "本轮.png")
        _, files = self.submit("[第二稿](草稿-v2.pdf) [第一稿](草稿-v1.pdf)\n![预览](预览-preview.png)", [receipt])
        self.assertEqual([f.path.name for f in files], ["草稿-v2.pdf", "草稿-v1.pdf", "预览-preview.png"])

    def test_examples_and_web_links_never_select_files(self):
        body = ("[来源](https://example.org/doc.pdf) [标题](#内容)\n"
                "`[下载](file.pdf)`\n```markdown\n![示例](a.png)\n```\n"
                "~~~\n[链接](不存在.txt)\n~~~")
        self.assertEqual(native.collect(self.root, body, []), (body, []))

    def test_reject_untrusted_paths_without_falling_back_to_drafts(self):
        image = self.png(self.root / "images" / "旧图.png")
        (self.task / "other.txt").write_bytes(b"private")
        (self.root / "out" / "other.txt").write_bytes(b"draft")
        (self.root / "in" / "user.txt").write_bytes(b"original")
        (self.root / ".local.txt").write_bytes(b"config")
        (self.root / "file.exe").write_bytes(b"binary")
        for target in ("../other.txt", str(self.task / "other.txt"), "missing/other.txt",
                       "in/user.txt", r"IN\user.txt", "out/../in/user.txt", ".local.txt",
                       "sandbox:/mnt/data/%2e%2e%2fother.txt", "//invalid/share/test.txt",
                       r"\\?\C:\invalid.txt", "con.txt", "out/other.txt:a.txt", "file.exe"):
            with self.subTest(target=target):
                text, files = self.submit(f"有效正文 [成品]({target})", [image])
                self.assertEqual(files, [])
                self.assertEqual(text, "有效正文 成品")
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_links_and_directory_reparse_points(self):
        other = self.task / "other"
        other.mkdir()
        source = other / "source.txt"
        source.write_bytes(b"source")
        os.link(source, self.root / "hard.txt")
        junction = self.root / "redirect"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(other), str(junction))
            self.addCleanup(junction.rmdir)
        else:
            junction.symlink_to(other, target_is_directory=True)
        for target in ("hard.txt", "redirect/source.txt"):
            with self.subTest(target=target):
                self.assertEqual(self.submit(f"[链接]({target})")[1], [])
        self.assertEqual(list(self.dest.iterdir()), [])

    def test_named_fresh_output_skips_old_files_examples_and_scratch(self):
        (self.root / "old.txt").write_bytes(b"old")
        before = native.candidates(self.root)
        for filename in ("out/new.txt", "scratch.txt", "ignored.txt", "demo.txt"):
            (self.root / filename).write_bytes(b"new")
        text = "old.txt 沿用。下载 `new.txt`。示例 `cat demo.txt`\n```\nignored.txt\n```"
        body, files = native.collect(self.root, text, [], before=before)
        self.assertEqual(body, text)
        self.assertEqual(files, [self.root / "out/new.txt"])

    def test_web_package_only_copies_direct_sibling_dependencies_and_original_bytes(self):
        before = native.candidates(self.root)
        page = self.root / "out" / "示例.html"
        page.write_bytes(b'<link href="./site.css" rel="stylesheet"><script src="js/app.js?v=2"></script>'
                         b'<script src="../other.js"></script><script src="https://example.org/lib.js"></script>'
                         b'<img src="%2e%2e/in/photo.png"><!-- <script src="draft.js"></script> -->')
        (page.parent / "js").mkdir()
        for path in ("out/js/app.js", "out/site.css", "other.js", "out/draft.js", "out/js/draft.js"):
            (self.root / path).write_bytes(b"123")
        self.png(self.root / "in/photo.png")
        text, files = native.collect(self.root, "[运行](out/示例.html)", [], before=before, destination=self.dest)
        self.assertEqual(text, "[运行](示例.html)")
        self.assertEqual([f.name for f in files], ["示例.html", "示例.html.zip"])
        with zipfile.ZipFile(files[1]) as package:
            self.assertEqual(package.namelist(), ["示例.html", "site.css", "js/app.js"])
            self.assertEqual(package.read("示例.html"), page.read_bytes())
            self.assertEqual(package.read("js/app.js"), b"123")
        reply = dict(content=text,files=[f.name for f in files],issues=[])
        self.assertEqual(len(execution.collect(self.task,reply,lambda:False)[1]),2)
        self.assertEqual(reply["issues"],[])

    def test_unavailable_item_during_validation_preserves_other_outputs(self):
        (self.dest / "good.txt").write_bytes(b"ok")
        item = dict(content="  原文  ",files=["gone.png","good.txt","broken.exe"],issues=[])
        text, outputs = execution.collect(self.task,item,lambda: False)
        self.assertEqual(text,"  原文  ")
        self.assertEqual([f.path.name for f in outputs],["good.txt"])
        self.assertEqual(item["issues"],["file:gone.png","file:broken.exe"])

    def test_unlinked_office_and_plain_paths_survive_without_exposing_drafts(self):
        import pptx
        doc = pptx.Presentation()
        doc.slides.add_slide(doc.slide_layouts[0])
        doc.save(self.root / "old.pptx")
        before = native.candidates(self.root)
        deck = self.root / "out/课件.pptx"
        doc.save(deck)
        (self.root / "out/draft.txt").write_bytes(b"private")
        self.png(self.root / "browser-preview.png")
        self.png(self.root / "in/input.png")
        (self.root / "package.json").write_bytes(b"{}")
        for text in ("课件已经做好。", "[查看](out/课件.pptx#page=2)", ""):
            issues = []
            _, files = native.collect(self.root,text,[],before=before,issues=issues)
            self.assertEqual(files,[deck])
            self.assertEqual(issues,[])
        folder = self.root / "另存"
        folder.mkdir()
        doc.save(folder / "新文件.pptx")
        _, files = native.collect(self.root,"已保存到 另存/新文件.pptx。",[],before=before)
        self.assertEqual(set(files),{deck,folder / "新文件.pptx"})

    def test_corrupt_office_never_reaches_upload(self):
        (self.root / "bad.pptx").write_bytes(b"fake deck")
        with self.assertRaises(execution.TaskError):
            native.collect(self.root, "[课件](bad.pptx)", [])
        with self.assertRaises(execution.TaskError):
            self.submit("[课件](bad.pptx)")

    def test_duplicate_names_budgets_and_cancel(self):
        for name in ("x.txt", "y.txt", "out/x.txt"):
            (self.root / name).write_bytes(b"hello")
        text, files = self.submit("[甲](x.txt)[乙](out/x.txt)")
        self.assertEqual([f.path.name for f in files], ["x.txt", "x（2）.txt"])
        self.assertIn("[乙](x（2）.txt)", text)
        for field, value in (("LIMIT", 9), ("MAX_FILES", 1)):
            with patch.object(native, field, value):
                _, files = native.collect(self.root, "[甲](x.txt)[乙](y.txt)", [])
                self.assertEqual([p.name for p in files], ["x.txt"])
        with self.assertRaises(execution.Cancelled):
            native.collect(self.root, "[甲](x.txt)", [], cancelled=lambda: True)
        self.assertEqual(len(list(self.dest.iterdir())), 2)


if __name__ == "__main__":
    unittest.main()
