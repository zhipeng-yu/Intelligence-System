"""Synthetic turn contracts. No network, model or signup."""
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from automation import workbench_desktop as desktop
from automation import workbench_materials as materials
from automation import workbench_worker as worker
from automation.workbench_tools import Tools
from tests.test_workbench_desktop import response, item, completed
from tests.test_workbench_stream import executor, task


class LegacyAdapter(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "in").mkdir()
        (self.root / "out").mkdir()
        self.external = Mock(side_effect=AssertionError("unexpected call"))
        self.tools = Tools(self.root, lambda: False, native=self.external, consult=self.external)
        self.message = {"role": "user", "content": "一共几个？", "files": []}

    def test_no_teaching_or_revision_brief(self):
        for text in ("一共几个？", "设计名著导读课教案", "帮我做招生海报"):
            current = dict(self.message, content=text)
            self.assertEqual(desktop.task_text([current], self.tools), text)
            revision = dict(self.message, content="只改最后一题")
            data = json.loads(desktop.task_text([current, revision], self.tools))
            self.assertEqual(data, {"earlier_history": False, "history": [{"role": "user", "content": text}],
                                    "current": {"role": "user", "content": revision["content"]}})

    def test_retains_current_and_file_version_handles(self):
        old = [dict(self.message, content="开始"+"长"*35000+"结尾", prior_files=[{"handle": "1-2-1"}]),
               dict(role="assistant", content="长"*60000, files=[])]
        kept = desktop.compact([*old, self.message], 3000)
        self.assertEqual(kept[-1]["content"], self.message["content"])
        self.assertTrue(kept[0]["content"].endswith("结尾"))
        self.assertEqual(kept[0]["prior_files"], old[0]["prior_files"])
        self.assertTrue(all(m.get("partial_context") for m in kept))
        self.assertLessEqual(sum(len(m["content"]) for m in kept), 3000)
        self.assertEqual(len(old[1]["content"]), 60000)

    def test_restricted_budget_is_enforced_before_tools_run(self):
        self.tools.options = {"budget": "local"}
        for tool, args in (("web_search", {"query": "公开问题"}), ("generate_image", {"prompt": "画一座山"}),
                           ("consult", {"tasks": ["算一算"]})):
            self.assertFalse(self.tools.dispatch(tool, args)["success"])
        self.external.assert_not_called()

    def test_pdf_scope_and_visible_figure_only(self):
        import pymupdf
        doc = pymupdf.open()
        self.addCleanup(doc.close)
        for _ in range(44):
            doc.new_page(width=200, height=300)
        doc.set_toc([[1, "山林", 3], [2, "第一章", 4], [2, "第二章", 9], [1, "田野", 23]])
        self.assertEqual(materials.book_scope(doc, "《山林》精读")[0], range(3, 23))
        for prompt in ("精读《山林》《田野》", "逐页精读《山林》", "精读《山》", "精读《山林》第4页"):
            self.assertIsNone(materials.book_scope(doc, prompt))
        doc[2].draw_rect((20, 20, 100, 150), fill=(0, 1, 0))
        doc.save(self.root / "in" / "book.pdf")
        args = dict(path="in/book.pdf", page=3, name="摘图.png", box=[0, 0, 500, 500])
        self.assertTrue(self.tools.dispatch("pdf_figure", args)["success"])
        with pymupdf.open(self.root / "out" / args["name"]) as pic:
            self.assertAlmostEqual(pic[0].rect.width / pic[0].rect.height, 2/3)
        for extra in ({"box": [200, 0, 801, 400]}, {"page": 46}, {"path": "../book.pdf"}):
            self.assertFalse(self.tools.dispatch("pdf_figure", {**args, **extra})["success"])
        self.assertFalse(self.tools.dispatch("deliver", {"names": [args["name"]]})["success"])

    def test_incremental_fix_preserves_targets_and_cannot_resend_failed_draft(self):
        lesson = {"targets": {"minutes": [5]}, "lessons": [{"sections": [{"minutes": 4, "explain": "怎样互评"}]}]}
        name = "课程.md"
        first = self.tools.dispatch("audit_lesson", {"name": name, "spec": json.dumps(lesson)})
        self.assertFalse(first["success"])
        self.assertIn("revise_draft", str(first["contentItems"]))
        def revise(path, value):
            edits = json.dumps([{"path": path, "value": value}])
            return self.tools.dispatch("revise_draft", {"name": name, "edits": edits})["success"]
        self.assertFalse(revise(["targets", "minutes", 0], 4))
        self.assertTrue(revise(["lessons", 0, "sections", 0, "minutes"], 5))
        self.assertTrue(revise(["lessons", 0, "sections", 0, "activity"], "同桌互评"))
        self.assertTrue(self.tools.dispatch("deliver", {"names": [name]})["success"])
        self.assertIn("同桌互评", self.tools.result("已核验")["content"])
        self.assertFalse(revise(["lessons", 0, "sections", 0, "minutes"], 7))
        self.assertFalse(self.tools.dispatch("deliver", {"names": [name]})["success"])
        self.assertEqual(self.tools.result("请核对")["files"], [])

    def test_design_patch_reuses_the_same_verified_spec(self):
        spec = {"name": "课件.png", "layers": [{"y": 200}], "poster": {"brand_count": 1}}
        with patch.object(self.tools, "design", side_effect=[{"success": False, "contentItems": []},
                                                             {"success": True}]) as design:
            self.assertFalse(self.tools.dispatch("design", {"spec": json.dumps(spec)})["success"])
            for field, ok in [(["poster", "brand_count"], False), (["layers", -1, "y"], False),
                              (["layers", 0, "y"], True)]:
                result = self.tools.dispatch("revise_draft", {"name": spec["name"],
                    "edits": json.dumps([{"path": field, "value": 80}])})
                self.assertEqual(result["success"], ok)
            self.assertEqual(design.call_args.args[0], {**spec, "layers": [{"y": 80}]})

    def test_no_instruction_overrides_review_turn_or_appended_verdict(self):
        ready = response(3, thread=dict(id="thread", ephemeral=True, path=None, turns=[], environments=[]),
                         approvalPolicy="never", sandbox={"type": "readOnly"}, isolatedDynamicTools=True,
                         model="manual", modelProvider="openai", reasoningEffort="high", instructionSources=[])
        text = "已生成文件"
        events = [response(1), response(2, account={"type": "chatgpt"}), ready, response(4, turn={"id":"turn"}),
                  item("agentMessage", phase="final_answer", text=text), completed()]
        child = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
            b"".join(json.dumps(x).encode()+b"\n" for x in events)))
        result = desktop.conversation(child, self.root, "manual", "high",
            {"messages": [self.message], "images": []}, lambda: False, self.tools)
        calls = [json.loads(x) for x in child.stdin.getvalue().splitlines()]
        start, = [x["params"] for x in calls if x["method"] == "thread/start"]
        self.assertFalse({"baseInstructions", "developerInstructions"} & start.keys())
        turn, = [x["params"] for x in calls if x["method"] == "turn/start"]
        self.assertEqual(turn["input"], [{"type": "text", "text": self.message["content"]}])
        self.assertEqual(result["reply"], {"content": text, "files": []})
        self.external.assert_not_called()

    def test_delivery_precedes_cleanup_but_slot_kept_until_cleanup(self):
        job = {**task(), "options": {"grade": "五"}}
        lease = worker.Lease(job, threading.Event())
        paths = []
        def execute(path, messages, cancelled, **options):
            self.assertEqual(options["options"], job["options"])
            paths.append(path)
            return {"content": "收到", "files": []}
        app = executor(execute)
        app.uses_options = True
        site = Mock(post=lambda *a: {"ok": True})
        with patch.object(worker, "_deliver", side_effect=lambda *a: self.assertTrue(paths[0].exists())) as send:
            worker.process(site, app, self.root, job, lease)
            send.assert_called_once()
        self.assertFalse(paths[0].exists())
