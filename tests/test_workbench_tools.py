"""Offline job capabilities. All examples use throwaway files and a scripted model."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from automation import workbench_desktop as desktop
from automation import workbench_tools as wt
from automation.workbench_execution import Cancelled
from tests.test_workbench_desktop import response, item, completed


class WorkbenchToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "in").mkdir()
        (self.root / "out").mkdir()
        def native(kind, prompt, images):
            if kind == "search":
                self.assertEqual(images, [])
                return {"text": "公开资料"}
            self.assertTrue(images[0].startswith("data:image/jpeg;base64,"))
            Image.new("RGB",(90,60),"red").save(self.root / "work/synthetic.png")
            return {"path":"work/synthetic.png"}
        self.tools = wt.Tools(self.root, lambda:False, native=native)

    def test_read_write_validate_and_explicit_delivery(self):
        for name in ("..\\x.txt", "C:x.txt", "file.txt:stream", "a/b.txt", "a"*253+".txt", "out.pdf"):
            self.assertFalse(self.tools.dispatch("write_file",{"name":name,"body":"text"})["success"])
        self.assertTrue(self.tools.dispatch("write_file",{"name":"测试.md","body":"# 你好"})["success"])
        self.assertTrue(self.tools.dispatch("write_file",{"name":"测试.md","body":"# 新版"})["success"])
        self.assertEqual(self.tools.read("out/测试.md")["text"],"# 新版")
        self.assertFalse(self.tools.dispatch("deliver",{"names":["虚构.md"]})["success"])
        self.assertTrue(self.tools.dispatch("deliver",{"names":["测试.md"]})["success"])
        self.assertTrue(self.tools.dispatch("write_file",{"name":"草稿.txt","body":"私有"})["success"])
        self.assertEqual(self.tools.result("完成"),{"content":"完成","files":["测试.md"]})
        for path in ("../outside.txt","out/../in/x.md","/in/user-1.png","in\\other.txt","work/../out/测试.md"):
            self.assertFalse(self.tools.dispatch("read_file", {"path":path})["success"])
        self.tools.cancelled = lambda: True
        with self.assertRaises(Cancelled):
            self.tools.dispatch("write_file",{"name":"测试.md","body":"过期"})

    def test_original_image_result_and_reference(self):
        Image.new("RGB",(70,70),"navy").save(self.root / "in/user-1.png")
        inp = {"prompt":"无字风景", "references":["in/user-1.png"]}
        ans = self.tools.dispatch("generate_image",inp)
        self.assertTrue(ans["success"])
        self.assertEqual(ans["contentItems"][1]["type"], "inputImage")
        self.assertFalse(self.tools.dispatch("export_image", {"path":"in/user-1.png","name":"图.png"})["success"])
        self.assertTrue(self.tools.dispatch("export_image", {"path":"work/synthetic.png","name":"图.png"})["success"])
        self.assertTrue(self.tools.dispatch("deliver",{"names":["图.png"]})["success"])
        self.assertEqual((self.root/"work/synthetic.png").read_bytes(),(self.root/"out/图.png").read_bytes())
        self.assertEqual(self.tools.dispatch("web_search",{"query":"公开问题"})["contentItems"][0]["text"],"公开资料")

    def test_later_text_turns_get_lazy_handles_without_eager_downloads(self):
        from automation.workbench_execution import prepare
        previous = dict(id="private-id", name="原件.txt", mime="text/plain", size=3)
        latest = dict(previous, id="current-id", name="本轮.txt")
        messages = [dict(role="user",content="前文",files=[previous],defer_files=True),
                    dict(role="assistant",content="答复",files=[]),
                    dict(role="user",content="追加问题",files=[latest],defer_files=True)]
        downloads = []
        def load(item, target):
            downloads.append(item["id"])
            target.write(b"old" if item is previous else b"new")
        prepared = prepare(messages, self.root, load, lambda: False, demo=False)
        self.assertEqual(downloads, ["current-id"])
        history = wt.History(messages, None, None, load)
        history.describe(prepared)
        self.assertEqual(prepared[0]["prior_files"], [dict(handle="1-1-1", name="原件.txt")])
        tools = wt.Tools(self.root, lambda: False, history=history)
        text = desktop.task_text(prepared, tools)
        self.assertNotIn("private-id", text)
        self.assertNotIn("current-id", text)
        self.assertIn("原件.txt", text)
        for _ in range(2):
            restored = tools.dispatch("restore_file", {"handle":"1-1-1"})
            self.assertTrue(restored["success"])
            path = json.loads(restored["contentItems"][0]["text"])["path"]
            self.assertEqual((self.root / path).read_bytes(), b"old")
        self.assertEqual(downloads, ["current-id","private-id"])
        self.assertFalse(tools.dispatch("restore_file", {"handle":"1-5-1"})["success"])

    def test_history_handles_are_lease_local(self):
        calls = []
        def earlier(cursor):
            calls.append(cursor)
            return {"messages":[{"role":"user","content":"旧问题","files":[
                {"id":"private-id","name":"早期.txt","mime":"text/plain","size":3}]}],"next_cursor":None}
        history = wt.History([], "private-cursor", earlier, lambda item, fp: fp.write(b"old"))
        with self.assertRaises(KeyError):
            history.open(self.root,"2-1-1",lambda:False)
        page = history.page(2)
        self.assertNotIn("private",str(page))
        self.assertIn("旧问题",str(page))
        self.assertEqual(history.page(3),{"end":True})
        self.assertEqual(calls,["private-cursor"])
        path = history.open(self.root, "2-1-1", lambda:False)
        self.assertEqual(self.tools.read(path)["text"],"old")
        self.assertEqual(history.open(self.root,"2-1-1",lambda:False),path)

    def test_protocol_accepts_only_current_registered_calls_and_keeps_free_text(self):
        auth = response(2,account={"type":"chatgpt"})
        ready = response(3,thread=dict(id="thread",ephemeral=True,path=None,turns=[],environments=[]),
                         approvalPolicy="never",sandbox={"type":"readOnly"},isolatedDynamicTools=True,
                         model="fake",modelProvider="openai",reasoningEffort="ultra",instructionSources=[])
        request = {"method":"item/tool/call","id":4,"params":{"threadId":"thread","turnId":"turn",
                   "callId":"x","tool":"write_file","arguments":{"name":"完成.md","body":"ok"}}}
        def call(*reqs):
            events = [response(1),auth,ready,*reqs,response(4,turn={"id":"turn"}),
                      item("dynamicToolCall",tool="write_file"),item("agentMessage",phase="commentary",text="进度"),
                      item("agentMessage",phase="final_answer",text="**完成**"),completed()]
            child = SimpleNamespace(stdin=io.BytesIO(),stdout=io.BytesIO(
                b"".join(json.dumps(x).encode()+b"\n" for x in events)))
            result = desktop.conversation(child,self.root,"fake","ultra","instructions",
                {"messages":[{"role":"user","content":"测试"}],"images":[]},lambda:False,self.tools)
            sent = [json.loads(line) for line in child.stdin.getvalue().splitlines()]
            self.assertNotIn("outputSchema",sent[-2]["params"])
            self.assertTrue(sent[-1]["result"]["success"])
            return result
        for field,value in (("threadId","wrong"),("turnId","bad"),("tool","shell"),("namespace","someone")):
            with self.assertRaises(ValueError):
                call({**request, "params":{**request["params"],field:value}})
        with self.assertRaises(ValueError):
            call(request,request)
        self.assertEqual(call(request)["reply"],{"content":"**完成**","files":["完成.md"]})

    def test_workbench_default_and_manual_choices_survive_refresh(self):
        app = desktop.Desktop.__new__(desktop.Desktop)
        app.cli = Path("fake")
        sol, astra = "gpt-6.2-sol", "gpt-6.3-astra"
        for host, effort, levels, expected in (
            (astra, "ultra", ["low", "medium", "high"], (sol, "medium")),
            (sol, "high", ["low", "medium", "high"], (sol, "medium")),
            (astra, "ultra", ["low", "high"], (astra, "ultra")),
        ):
            with self.subTest(host=host, levels=levels):
                rows = [dict(id=astra, name=astra, is_default=True, efforts=["high", "ultra"], default_effort="high"),
                        dict(id=sol, name=sol, is_default=False, efforts=levels, default_effort="low")]
                verified = {"ready": True, "model": host, "effort": effort}
                with patch.object(desktop, "discover", return_value=rows), \
                        patch.object(desktop, "cli_environment", return_value={}), \
                        patch.object(app, "invoke", return_value=verified):
                    app.refresh_models(self.root, lambda: False)
                self.assertEqual(sum(row["is_default"] for row in app.catalog), 1)
                self.assertEqual(desktop.resolve_options(app.catalog, "default", "default"), expected)
                self.assertEqual(desktop.resolve_options(app.catalog, astra, "ultra"), (astra, "ultra"))
                self.assertEqual(desktop.resolve_options(app.catalog, sol, "low"), (sol, "low"))
                if host == astra:
                    self.assertEqual(app.catalog[0]["default_effort"], "ultra")
                if "medium" not in levels:
                    with self.assertRaises(desktop.TaskError):
                        desktop.resolve_options(app.catalog, sol, "medium")

    def test_catalog_tracks_verified_desktop_defaults(self):
        rows=[dict(id=m,name=m,is_default=m=="a",efforts=["low","medium","ultra"],default_effort="medium")
              for m in ("a","b")]
        app=desktop.Desktop.__new__(desktop.Desktop)
        app.cli=Path("fake")
        with patch.object(desktop,"discover",return_value=rows),patch.object(desktop,"cli_environment",return_value={}),\
                patch.object(app,"invoke",return_value={"ready":True,"model":"b","effort":"ultra"}):
            app.refresh_models(self.root,lambda:False)
        self.assertEqual(desktop.resolve_options(app.catalog,"default","default"),("b","ultra"))
        self.assertEqual(desktop.resolve_options(app.catalog,"a","low"),("a","low"))
