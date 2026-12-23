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
from automation import workbench_plan as plan
from automation import workbench_worker as worker
from automation.workbench_tools import Tools
from tests.test_workbench_desktop import response, item, completed
from tests.test_workbench_stream import executor, task


class Planning(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "in").mkdir()
        (self.root / "out").mkdir()
        self.external = Mock(side_effect=AssertionError("unexpected call"))
        self.tools = Tools(self.root, lambda: False, native=self.external, consult=self.external)
        self.message = {"role": "user", "content": "一共几个？", "files": []}

    def test_short_question_and_revision_context(self):
        self.assertEqual(desktop.task_text([self.message], self.tools), "一共几个？")
        content = [dict(self.message, content="设计名著导读课教案"), dict(self.message, content="只改最后一题")]
        instruction = str(plan.brief(content, {}))
        self.assertIn("版本", instruction)
        self.assertIn("audit_lesson", instruction)
        self.assertIn("插图", instruction)
        self.assertIn("码位", str(plan.brief([dict(self.message, content="帮我做招生海报")], {})))
        self.assertEqual(plan.preferences(dict(grade="四", style="图文", budget="free", model="other")),
                         dict(grade="四", style="图文"))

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
        for budget, repairing in (("local", False), ("review", True)):
            self.tools.options = {"budget": budget}
            self.tools.repairing = repairing
            for tool, args in (("web_search", {"query": "公开问题"}), ("generate_image", {"prompt": "画一座山"}),
                               ("consult", {"tasks": ["算一算"]})):
                self.assertFalse(self.tools.dispatch(tool, args)["success"])
        self.external.assert_not_called()

    def test_missing_image_and_choice_outside_question(self):
        issues = plan.issues("![图](1.png)\n\n" + chr(96)*3 + "quiz\n选哪项\nA. 水\nB. 木\n答案：C\n"+chr(96)*3, [], "")
        self.assertEqual(len(issues), 2)
        self.assertTrue(plan.issues("已生成文件", [], ""))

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

    def review(self, verdict="通过", switch=0, files=False):
        account = {"type": "chatgpt"}
        ready = response(3, thread=dict(id="thread", ephemeral=True, path=None, turns=[], environments=[]),
                         approvalPolicy="never", sandbox={"type": "readOnly"}, isolatedDynamicTools=True,
                         model="manual", modelProvider="openai", reasoningEffort="high", instructionSources=[])
        if files:
            self.tools.dispatch("write_file", {"name": "前稿.md", "body": "须修改"})
            self.tools.dispatch("deliver", {"names": ["前稿.md"]})
        self.tools.reviewer = Mock(return_value=verdict)
        events = [response(1), response(2, account=account), ready, response(4, turn={"id":"turn"}),
                  item("agentMessage", phase="final_answer", text="前稿"), completed()]
        for n in (9, 10):
            events.append(response(n, account={**account, "other": True} if switch == n else account))
        fixed = item("agentMessage", phase="final_answer", text="修订稿")
        fixed["params"]["turnId"] = "fixed"
        end = completed()
        end["params"]["turn"]["id"] = "fixed"
        events.extend([response(8, turn={"id": "fixed"}), fixed, end])
        child = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(
            b"".join(json.dumps(x).encode()+b"\n" for x in events)))
        result = desktop.conversation(child, self.root, "manual", "high", "test",
            {"messages": [self.message], "images": []}, lambda: False, self.tools)
        turns = [x["params"] for x in map(json.loads, child.stdin.getvalue().splitlines())
                 if x.get("method") == "turn/start"]
        self.assertTrue(all(t["model"] == "manual" and t["effort"] == "high" for t in turns))
        self.assertLessEqual(len(turns), 2)
        return result

    def test_independent_review_runs_once_and_keeps_explicit_choices(self):
        self.assertEqual(self.review("修改：问题不明确")["reply"]["content"], "修订稿")
        self.tools.reviewer.assert_called_once_with({"content": "前稿", "files": []})
        self.assertTrue(self.tools.repairing)

    def test_revision_requires_fresh_selection(self):
        self.assertTrue(self.review("修改：日期错误", files=True)["revision_failed"])

    def test_login_change_before_review(self):
        self.assertTrue(self.review(switch=9)["offline"])
        self.tools.reviewer.assert_not_called()

    def test_login_change_after_review(self):
        self.assertTrue(self.review("修改：算错", switch=10)["offline"])
        self.assertFalse(self.tools.repairing)

    def test_review_unavailable_is_explicit_and_not_replayed(self):
        self.assertIn("独立复核未完成", self.review("无法判断")["reply"]["content"])
        self.tools.reviewer.assert_called_once()
        self.assertFalse(self.tools.repairing)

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
