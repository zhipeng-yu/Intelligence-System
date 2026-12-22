"""Round-trip synthetic files only. Never start a model, Office or a server."""
import base64
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

import pymupdf as pdf
from PIL import Image

from automation import workbench_execution as execution
from automation import workbench_materials as materials


class MaterialTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.out = self.root / "out"
        self.out.mkdir()
        (self.root / "in").mkdir()

    def invoke(self, action, *, status=0, **payload):
        reply = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(materials.__file__).resolve())],
            cwd=self.root, env=execution.clean_environment(self.root), capture_output=True,
            input=json.dumps({"action": action, **payload}, ensure_ascii=False).encode("utf-8"), timeout=30)
        self.assertEqual(reply.returncode, status)
        self.assertEqual(reply.stderr, b"")
        if status:
            self.assertEqual(reply.stdout, b"")
            return
        return json.loads(reply.stdout)

    def prepared(self, inputs):
        items = [{"name": name, "id": str(i), "size": len(data),
                  "mime": execution.FORMATS[execution.extension(name)]}
                 for i, (name, data) in enumerate(inputs)]
        return execution.prepare([{"role": "user", "content": "核对材料", "files": items}], self.root,
                                 lambda item, stream: stream.write(inputs[int(item["id"])][1]),
                                 lambda: False, demo=False)

    def test_render_then_collect_validate_and_extract_a_revision(self):
        self.assertEqual(self.invoke("check"), {"ok": True})
        body = "练习\n一、18 × 4 = ____\n---\n参考答案\n72"
        outputs = {
            "讲义.pdf": body, "教案.docx": body, "课件.pptx": body,
            "算式.xlsx": "问题\t答案\t备注\n18 × 4\t72\t=1+2",
            "统计.csv": "数字,备注\n-12,=1+2", "展示.html": "<p>练习</p>",
            "小卡片.png": "口算练习\n18 × 4", "卡片.jpg": "口算练习\n18 × 4",
            "终稿.webp": "口算练习\n18 × 4", "备课包.zip": "讲义.pdf\n教案.docx\n统计.csv",
        }
        reply = self.invoke("render", files=[{"name": name, "body": text} for name, text in outputs.items()])
        self.assertEqual(reply, {"files": list(outputs)})
        _, delivered = execution.collect(self.root, {"content": "完成", **reply}, lambda: False)
        self.assertEqual(len(delivered), len(outputs))
        # Acceptance by the actual Pages file validator, including every ZIP entry.
        subprocess.run(["node", "--input-type=module", "-e", """
            import {readFileSync,readdirSync} from 'node:fs';
            import {join} from 'node:path';
            import {validateFile} from './functions/api/workbench/_files.js';
            const root=process.argv[1];
            for(const name of readdirSync(root)){
              const check=await validateFile(new File([readFileSync(join(root,name))],name));
              if (check.error) throw Error(name + ' ' + check.error);
            }
        """, str(self.out)], cwd=Path(__file__).resolve().parents[1], timeout=30, check=True)
        with pdf.open(self.out / "讲义.pdf") as doc:
            self.assertEqual(doc.page_count, 2)
            self.assertIn("练习", doc[0].get_text())
            self.assertIn("参考答案", doc[1].get_text())
        with zipfile.ZipFile(self.out / "算式.xlsx") as book:
            self.assertNotIn(b"<f>", book.read("xl/worksheets/sheet1.xml"))
        self.assertIn("-12,'=1+2", (self.out / "统计.csv").read_text(encoding="utf-8-sig"))
        reply = self.invoke("extract", messages=self.prepared([(f.path.name, f.path.read_bytes()) for f in delivered]))
        items = reply["messages"][0]["files"]
        self.assertEqual(len(reply["images"]), 7)
        self.assertNotIn("path", items[0])
        for i in [0, 1, 2, 9]:
            self.assertIn("参考答案", items[i]["material"])
        self.assertIn("B2 72", items[3]["material"])
        self.assertIn("C2 =1+2", items[3]["material"])
        self.assertEqual(items[6]["material"], "图3")
        for url in reply["images"]:
            prefix, data = url.split(",", 1)
            self.assertEqual(prefix, "data:image/jpeg;base64")
            with Image.open(io.BytesIO(base64.b64decode(data, validate=True))) as picture:
                self.assertLessEqual(max(picture.size), 1600)
                picture.verify()

    def test_scanned_pdf_and_embedded_photo_without_exif(self):
        from docx import Document
        source = io.BytesIO()
        exif = Image.Exif()
        exif[270] = "synthetic-private-metadata"
        Image.new("RGB", (240, 360), "green").save(source, "JPEG", exif=exif)
        with pdf.open() as doc:
            page = doc.new_page()
            page.insert_image(page.rect, stream=source.getvalue())
            scan = doc.tobytes()
        word = Document()
        word.add_paragraph("课堂观察")
        word.add_picture(source)
        output = io.BytesIO()
        word.save(output)
        reply = self.invoke("extract", messages=self.prepared(
            [("扫描件.pdf", scan), ("记录.docx", output.getvalue()), ("原图.jpg", source.getvalue())]))
        self.assertEqual(len(reply["images"]), 3)
        files = reply["messages"][0]["files"]
        self.assertIn("第1页 图1", files[0]["material"])
        self.assertIn("课堂观察", files[1]["material"])
        self.assertIn("图2", files[1]["material"])
        for url in reply["images"]:
            self.assertNotIn(b"synthetic-private-metadata", base64.b64decode(url.split(",")[1]))

    def test_context_limits_never_return_partial_content(self):
        self.invoke("extract", status=3, messages=self.prepared([("长文.txt", b"x" * (materials.MAX_CHARS + 10))]))
        pic = io.BytesIO()
        Image.new("RGB", (8, 8), "red").save(pic, "PNG")
        batch = [("单页.png", pic.getvalue())] * (materials.MAX_IMAGES + 1)
        self.invoke("extract", status=3, messages=self.prepared(batch))

    def test_only_prepared_paths_and_new_regular_output_names(self):
        marker = self.root / "target.txt"
        marker.write_bytes(b"private")
        msg = self.prepared([("AGENTS.md", b"synthetic")])
        msg[0]["files"][0]["path"] = "in/../target.txt"
        self.invoke("extract", status=2, messages=msg)
        msg[0]["files"][0]["path"] = "in/user-1.md"
        msg[0]["files"][0]["name"] = "test.md"
        link = self.root / "in" / "user-1.md"
        link.unlink()
        os.link(marker, link)
        self.invoke("extract", status=2, messages=msg)
        for name in ["../target.txt", r"..\target.txt", "NUL.txt", "target.txt:alternate.txt", "work.exe"]:
            self.invoke("render", status=2, files=[{"name": name, "body": "do not execute"}])
        self.invoke("render", status=2, files=[{"name": "bundle.zip", "body": "../target.txt"}])
        self.assertEqual(marker.read_bytes(), b"private")

    def test_never_load_external_xml_entities_or_run_text(self):
        outside = self.root / "target.txt"
        outside.write_bytes(b"private")
        zip_data = io.BytesIO()
        with zipfile.ZipFile(zip_data, "w") as book:
            book.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY y SYSTEM "' +
                          outside.as_uri() + '">]><x>&y;</x>')
        self.invoke("extract", status=2, messages=self.prepared([("示例.docx", zip_data.getvalue())]))
        code = "open('target.txt', 'w').write('oops')"
        self.invoke("render", files=[{"name": "example.py", "body": code}])
        self.assertEqual((self.out / "example.py").read_text(encoding="utf-8"), code)
        self.assertEqual(outside.read_bytes(), b"private")


if __name__ == "__main__":
    unittest.main()
