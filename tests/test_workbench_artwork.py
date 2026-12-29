"""Task-local artwork, proof and revision tests. No account, service or model."""
import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image, ImageChops, PngImagePlugin

from automation import workbench_design as layout
from automation import workbench_tools as tools
from automation.workbench_execution import TaskError
from automation.workbench_desktop import conversation
from tests.test_workbench_desktop import completed, response
from types import SimpleNamespace


class ArtworkTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        for name in ("in", "out"):
            (self.root / name).mkdir()
        self.calls = []

        def native(kind, prompt, images):
            self.calls.append((kind, prompt, images))
            Image.new("RGB", (600, 400), (len(self.calls), 80, 60)).save(self.root / "work/native.png")
            return {"path": "work/native.png"}

        self.app = tools.Tools(self.root, lambda: False, native=native)
        self.submit = self.app.dispatch
        self.path = self.root / "out/proof.png"
        reading = patch.object(tools, "recognize", return_value=[])
        reading.start()
        self.addCleanup(reading.stop)

    def test_reference_is_original_pixels_without_private_metadata(self):
        raw = Image.new("RGBA", (2048, 650), (12, 30, 60, 30))
        raw.putpixel((2000, 350), (255, 0, 0, 255))
        meta = PngImagePlugin.PngInfo()
        meta.add_text("Note", "private tag")
        raw.save(self.root / "in/source.png", pnginfo=meta)
        request = {"references": ["in/source.png"], "lettering": ["读书节"], "prompt": "只改标题"}
        result = self.submit("generate_image", request)
        self.assertTrue(result["success"])
        (kind, prompt, (image,)), = self.calls
        self.assertEqual(kind, "image")
        self.assertEqual(json.loads(prompt), {"prompt": "只改标题", "lettering": ["读书节"]})
        self.assertTrue(image.startswith("data:image/png;base64,"))
        with Image.open(io.BytesIO(base64.b64decode(image.split(",")[1]))) as ref:
            self.assertNotIn("Note", ref.info)
            self.assertEqual(ref.size, raw.size)
            self.assertEqual(ref.tobytes(), raw.tobytes())
        (self.root / "in/wrong.txt").write_text("sample")
        for path in ("in/wrong.txt", "../source.png", "out/none.png"):
            self.assertFalse(self.submit("generate_image", {**request, "references":[path]})["success"])
        self.assertEqual(len(self.calls), 1)

    def test_replace_native_image_reject_preview_or_modified_scratch(self):
        self.submit("generate_image", {"prompt":"原图"})
        request = {"path":"work/native.png", "name":"proof.png"}
        self.assertTrue(self.submit("export_image", request)["success"])
        first = self.path.read_bytes()
        self.assertTrue(self.submit("deliver", {"names":["proof.png"]})["success"])
        self.submit("generate_image", {"prompt":"更改"})
        self.assertTrue(self.submit("export_image", request)["success"])
        self.assertNotEqual(self.path.read_bytes(), first)
        with self.assertRaises(TaskError):
            self.app.result("成品")
        for path in ("work/preview.png", "work/native.png"):
            (self.root / path).write_bytes(first)
            self.assertFalse(self.submit("export_image", {**request, "path":path})["success"])
        self.assertFalse(self.submit("deliver", {"names":["proof.png"]})["success"])
        self.submit("generate_image", {"prompt":"重新生成"})
        self.assertTrue(self.submit("export_image", request)["success"])
        self.assertTrue(self.submit("deliver", {"names":["proof.png"]})["success"])
        self.assertEqual(self.app.result("成品")["files"], ["proof.png"])
        self.assertFalse(self.submit("deliver", {"names":["missing.png"]})["success"])
        self.assertEqual(self.app.result("未完成")["files"], [])

    def test_crop_and_local_revision_leave_every_other_pixel_unchanged(self):
        base = Image.new("RGBA", (600, 800), "white")
        base.paste((108, 36, 72, 100), (0, 0, 600, 550))
        base.paste("green", (250, 610, 330, 652))
        base.save(self.root / "in/old.png")
        crop = self.submit("read_file", {"path":"in/old.png", "region":[250,610,80,42]})
        with Image.open(io.BytesIO(base64.b64decode(crop["contentItems"][1]["imageUrl"].split(",")[1]))) as image:
            self.assertEqual(image.size, (80, 42))
            self.assertEqual(image.getpixel((0,0)), (0,128,0))
        for region in ([0,0,610,1], [-1,10,1,1], [True,1,1,1]):
            self.assertFalse(self.submit("read_file", {"path":"in/old.png", "region":region})["success"])
        spec = {"name":"proof.png", "base":"in/old.png", "layers":[
            {"type":"clear", "x":160, "y":580, "w":280, "h":100},
            {"text":"新地点", "x":160, "y":580, "w":280, "h":100, "color":"#112244", "align":"center"}]}
        reply = self.submit("design", {"spec":json.dumps(spec)})
        self.assertTrue(reply["success"])
        report = json.loads(reply["contentItems"][0]["text"])
        with Image.open(self.path) as revised:
            diff = ImageChops.difference(base, revised).getbbox(alpha_only=False)
            x,y,r,b = diff
            self.assertEqual(report["changed_box"], [x,y,r-x,b-y])
            self.assertTrue(160 <= x < r <= 440 and 580 <= y < b <= 680)
        self.assertTrue(self.submit("deliver", {"names":["proof.png"]})["success"])
        Image.new("RGB",(600,800),"black").save(self.path)
        result = self.submit("deliver", {"names":["proof.png"]})
        self.assertFalse(result["success"])
        self.assertEqual(result["contentItems"][1]["type"], "inputImage")

    def test_glyphs_contrast_clipping_coverage_and_repair(self):
        text = {"text":"校园开放日", "x":50, "y":100, "size":52, "font":"arial"}
        model = {"name":"proof.png", "width":500, "height":400}
        for layers, marker in (
                ([{**text, "text":"📘"}], "缺字"),
                ([{**text, "color":"#FFFFFF"}], "底色"),
                ([{**text, "x":-30}], "超出画布"),
                ([text, {"type":"rect", "fill":"#EEEEEE"}], "遮住")):
            with self.subTest(marker=marker):
                report = layout.render(self.root, {**model, "layers":layers})
                self.assertIn(marker, str(report["errors"]))
        def design(layers):
            return self.submit("design", {"spec":json.dumps({**model,"layers":layers})})
        self.assertFalse(design([text, {"type":"rect"}])["success"])
        self.assertTrue(self.submit("read_file", {"path":"out/proof.png"})["success"])
        self.assertFalse(self.submit("deliver", {"names":["proof.png"]})["success"])
        fixed = design([text])
        self.assertTrue(fixed["success"])
        self.assertIn("微软雅黑", fixed["contentItems"][0]["text"])
        self.assertTrue(self.submit("deliver", {"names":["proof.png"]})["success"])
        lines = list(layout.wrap("请带一本书，参与活动！", layout.typeface("yahei",40,False),200))
        self.assertFalse(any(line.startswith(("，","！")) for line in lines))

    def test_read_back_office_packages_before_delivery(self):
        doc = {"name":"原件.docx","blocks":[{"text":"地点在一楼"}]}
        result = self.submit("design", {"spec":json.dumps(doc)})
        self.assertIn("地点在一楼", result["contentItems"][0]["text"])
        (self.root / "out/原件.docx").rename(self.root / "in/old.docx")
        edit = {"name":"新版.docx","revise":"in/old.docx","replace":[{"from":"一楼","to":"三楼"}]}
        reply = self.submit("design", {"spec":json.dumps(edit)})
        self.assertIn("地点在三楼", reply["contentItems"][0]["text"])
        bad = {**edit,"revise":"out/新版.docx"}
        self.assertFalse(self.submit("design", {"spec":json.dumps(bad)})["success"])
        sheet = {"name":"人数.xlsx","sheets":[{"rows":[["人数"],[3],[4],[{"op":"SUM","range":"A2:A3"}]]}]}
        reply = self.submit("design", {"spec":json.dumps(sheet)})
        self.assertIn("SUM(A2:A3)", reply["contentItems"][0]["text"])
        self.assertEqual(self.app.result("尚未确认")["files"], [])
        self.assertFalse(self.submit("deliver", {"names":["新版.docx"]})["success"])

    def test_failed_layout_is_not_deliverable_and_translucent_veil_is_not_occlusion(self):
        text = {"text":"校运会", "x":60, "y":50, "size":48}
        spec = {"name":"proof.png", "width":640, "height":480, "layers":[text, {"type":"rect","opacity":.03}]}
        self.assertNotIn("errors", layout.render(self.root, spec))
        for name in ("检查.pdf", "检查.pptx"):
            data = {**spec, "name":name, "layers":[{**text, "x":-40}]}
            self.assertFalse(self.submit("design", {"spec":json.dumps(data)})["success"])
            self.assertFalse(self.submit("deliver", {"names":[name]})["success"])
        transparent = Image.new("RGBA", (640,480))
        transparent.paste("red", (40, 30, 90, 100))
        transparent.save(self.root / "in/base.png")
        layout.render(self.root, {"name":"proof.png","base":"in/base.png","layers":[
            {"type":"clear","x":39,"y":29,"w":53,"h":73}]})
        with Image.open(self.path) as result:
            self.assertEqual(result.getbbox(), None)

    def test_completed_file_only_turn_requires_explicit_success_and_current_bytes(self):
        def finish(end):
            start = response(3,thread=dict(id="thread",ephemeral=True,path=None,turns=[],environments=[]),
                             approvalPolicy="never",sandbox={"type":"readOnly"},isolatedDynamicTools=True,
                             model="fake",modelProvider="openai",reasoningEffort="medium",instructionSources=[])
            events = [response(1), response(2,account={"type":"chatgpt"}), start, response(4,turn={"id":"turn"}), end]
            child = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
                b"".join(json.dumps(e).encode()+b"\n" for e in events)))
            return conversation(child,self.root,"fake","medium",
                {"messages":[{"role":"user","content":"只交文件"}],"images":[]},lambda:False,self.app)
        self.submit("write_file", {"name":"通知.txt","body":"通知"})
        with self.assertRaises(ValueError):
            finish(completed())
        self.submit("deliver", {"names":["通知.txt"]})
        with self.assertRaises(ValueError):
            finish(completed("failed"))
        self.assertEqual(finish(completed())["reply"], {"content":"已附上 1 个文件。","files":["通知.txt"]})
        self.submit("write_file", {"name":"通知.txt","body":"改稿"})
        with self.assertRaises(ValueError):
            finish(completed())
