"""Offline checks of the reviewed draft and exported lesson, with synthetic PDF pages."""
from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf as pdf

from automation.workbench_execution import Cancelled, TaskError
from automation.workbench_lesson import audit_lesson, render_lesson
from automation.workbench_tools import Tools


class LessonTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for folder in ("in", "out", "work"):
            (self.root / folder).mkdir()
        self.section = {
            "title": "两次观察", "minutes": 15, "kind": "original", "text": "河面结冰了。阳光下，冰渐渐融化。",
            "explain": "先描述变化，再说理由。",
            "dialogue": "老师问，两次观察有什么不同？\n学生说，第二次看见冰化了。",
            "questions": [
                {"ask": "观察对象是什么？", "choices": ["河面", "天空"], "answer": "A", "reason": "首句写的是河面。"},
                {"ask": "你会怎样记录？", "open": True, "answer": "能记录地点、时间与变化。"},
            ],
        }
        self.draft = {
            "title": "冬日观察", "targets": {"minutes": [20], "lengths": [13], "mixed": True,
                                           "questions": 2, "per_passage": 2, "summaries": True, "closing": True},
            "lessons": [{"title": "读懂变化", "sections": [{"minutes": 5, "activity": "看图预测。"}, self.section],
                         "summary": "说出先后变化。"}],
            "closing": "把观察方法用在新的场景中。",
        }

    def book(self):
        self.draft["source"] = "in/user-1.pdf"
        path = self.root / self.draft["source"]
        with pdf.open() as doc:
            for text in ("Sunrise.\n第2页\nIce formed.", "Sun rose.\nIce melted.\nTemperature: 1 0", ""):
                page = doc.new_page()
                if text:
                    page.insert_text((20, 35), text, fontname="china-s")
            doc.save(path)
        return path

    def review(self):
        return audit_lesson(self.root, json.dumps(self.draft, ensure_ascii=False), lambda: False)

    def test_quote_boundaries_use_only_unique_verified_text(self):
        self.book()
        self.draft["targets"].pop("lengths")
        self.section.pop("text")
        self.section.update(kind="quote", edges=["Ice formed.", "Ice melted."], page=1, end=2)
        tools = Tools(self.root, lambda: False)
        saved = tools.dispatch("audit_lesson", {"spec": json.dumps(self.draft), "name": "教案.md"})
        self.assertTrue(saved["success"], saved)
        text = (self.root / "out/教案.md").read_text("utf-8")
        self.assertIn("Sun rose.", text)
        self.assertNotIn("Sunrise", text)
        self.assertNotIn("Temperature", text)
        self.assertIn("原文节选（PDF 第1、2页）", text)
        with self.assertRaises(ValueError):
            render_lesson(json.dumps(self.draft))
        self.section["edges"][1] = "Ice vapour."
        self.fails("起止原句")

    def test_quote_ambiguity_markup_and_disordered_boundaries_fail_closed(self):
        self.book()
        self.section.pop("text")
        self.section.update(kind="quote", page=1, edges=["雨后的操场上", "红花开得真美"])
        with patch("automation.workbench_lesson._load", return_value={1:"雨后的操场上***开满红花开得真美"}):
            sample = audit_lesson(self.root, json.dumps(self.draft), lambda: False, include_body=True)
            self.assertTrue(sample["ok"], sample)
            self.assertIn("* * *", sample["body"])
        for s, reason in [("雨后的操场上雨后的操场上红花开得真美", "不唯一"),
                          ("雨后的操场上<script>红花开得真美", "纯文本"),
                          ("红花开得真美雨后的操场上", "顺序")]:
            with patch("automation.workbench_lesson._load", return_value={1:s}):
                self.fails(reason)
        self.section["kind"] = "retell"
        self.fails("仅逐字原文")

    def fails(self, expected):
        report = self.review()
        self.assertFalse(report["ok"], report)
        self.assertIn(expected, " ".join(report["errors"]))

    def test_teacher_markdown_and_inline_materials_share_the_same_draft(self):
        self.section.update(image={"name": "消融.webp", "caption": "观察记录"},
                            timeline=[["清晨", "结冰"], ["午后", "融化"]],
                            compare=[["状态", "固态和液态"], ["温度", "待测"]])
        report = self.review()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["stats"]["images"], ["消融.webp"])
        self.assertEqual(report["stats"]["lengths"], [13])
        output = render_lesson(json.dumps(self.draft))
        for text in ["# 冬日观察", "## 第1课 · 读懂变化（20分钟）", "05–20 分钟 · 两次观察",
                     "**原创文段**", "**精讲**", "老师问", "学生说", "![观察记录](消融.webp)",
                     "```timeline\n清晨 | 结冰\n午后 | 融化\n```", "```compare\n状态 | 固态和液态",
                     "A. 河面\nB. 天空\n答案：A　首句写的是河面。\n```", "答案：能记录地点、时间与变化。",
                     "第1课小结", "全课总结"]:
            self.assertIn(text, output)
        self.assertEqual(output.count("```quiz\n"), 2)
        self.assertNotIn("user-1.pdf", output)

    def test_distinct_lengths_do_not_reuse_a_long_passage_or_count_punctuation(self):
        self.draft["targets"]["lengths"] = [10, 13]
        self.fails("至少要有2段")
        self.draft["lessons"][0]["sections"][0].update(kind="original", text="甲乙，丙丁。戊己庚辛壬 30！")
        self.fails("10个汉字")
        self.draft["lessons"][0]["sections"][0]["text"] = self.section["text"]
        self.fails("重复")

    def test_missing_questions_minutes_and_summaries_reported_together(self):
        self.section["minutes"] = 14
        del self.draft["lessons"][0]["summary"], self.draft["closing"]
        self.section["questions"].pop()
        report = self.review()
        self.assertFalse(report["ok"])
        for text in ["小结", "全课总结", "19", "互动题不足", "开放题", "共1题"]:
            self.assertIn(text, "\n".join(report["errors"]))

    def test_no_passage_cannot_vacuously_satisfy_mixed(self):
        del self.section["kind"], self.section["text"], self.draft["targets"]["lengths"]
        self.fails("分段正文")

    def test_question_quality_and_answer_range(self):
        q = self.section["questions"][0]
        q.update(choices=["甲", "甲"], answer="C")
        self.fails("重复选项")
        self.fails("答案不对应")
        q["answer"] = "AB"
        self.fails("答案不对应")
        self.section["questions"][1]["ask"] = q["ask"]
        self.fails("题干重复")

    def test_mathematical_choices_are_text_and_missing_answer_has_a_location(self):
        self.section["questions"][0]["choices"] = ["x<y", "x>y"]
        self.assertTrue(self.review()["ok"])
        del self.section["questions"][1]["answer"]
        self.fails("第1课第2环节第2题")

    def test_preformatted_question_and_option_labels_are_emitted_once(self):
        q, open_ended = self.section["questions"]
        q.update(ask="1. 哪种现象？", choices=["A. 结冰", "B、蒸发", "（C）沸腾"], answer="A")
        open_ended["ask"] = "2、开放题：请自拟实验。"
        self.assertTrue(self.review()["ok"])
        text = render_lesson(json.dumps(self.draft))
        self.assertIn("1. 哪种现象？\nA. 结冰\nB. 蒸发\nC. 沸腾\n答案：A", text)
        self.assertIn("2. 开放题 · 请自拟实验。", text)
        q.update(ask="1.5 米是几厘米？", choices=["150", "15"])
        self.assertIn("1. 1.5 米是几厘米？", render_lesson(json.dumps(self.draft)))

    def test_misaligned_or_empty_labels_cannot_change_a_key_or_hide_duplicates(self):
        q = self.section["questions"][0]
        for choices, why in [(["B. 甲", "A. 乙"], "顺序"), (["A. 甲", "乙"], "编号"),
                             (["A. 甲", "B. 甲"], "重复选项"), (["A. 甲", "B."], "非空")]:
            with self.subTest(choices=choices):
                q["choices"] = choices
                self.fails(why)
        q.update(choices=["A. 甲", "B. 乙"], answer="C")
        self.fails("答案不对应")

    def test_repeated_minutes_are_removed_without_losing_page_ranges_or_order(self):
        lesson = self.draft["lessons"][0]
        lesson["title"] = "第一节课（20分钟）｜天气变化 · 第2—4章"
        lesson["sections"][0]["title"] = "P01｜预测（00—05分钟）"
        self.section["title"] = "P02—03｜读图（05—20分钟；PDF第13—14页）"
        text = render_lesson(json.dumps(self.draft))
        self.assertIn("## 第1课 · 天气变化 · 第2—4章（20分钟）\n", text)
        self.assertIn("### 00–05 分钟 · P01｜预测\n", text)
        self.assertIn("### 05–20 分钟 · P02—03｜读图（PDF第13—14页）\n", text)
        self.assertEqual(text.count("20分钟"), 1)
        self.section["title"] = "P02（PDF第8页；5至20分钟；板书）"
        self.assertIn("P02（PDF第8页；板书）", render_lesson(json.dumps(self.draft)))

    def test_topic_numbers_remain_and_conflicting_time_is_not_silently_removed(self):
        self.draft["lessons"][0]["title"] = "20分钟能跑多远？"
        self.section["title"] = "-5°C 和 5°C（05—15分钟）"
        text = render_lesson(json.dumps(self.draft))
        self.assertIn("20分钟能跑多远？", text)
        self.assertIn("-5°C 和 5°C（05—15分钟）", text)
        self.assertIn("排程", "".join(self.review()["warnings"]))

    def test_timed_recaps_appear_before_final_synthesis_without_duplicate_headings(self):
        self.draft["targets"] = {"minutes": [20, 15], "summaries": True, "closing": True}
        self.section["title"] = "P02｜第一课小结（05—20分钟）—第一节课到此结束"
        self.draft["lessons"].append({
            "title": "第二节课（15分钟）｜小组讨论",
            "sections": [{"minutes": 10, "title": "P03｜后半部小结（00—10分钟）", "activity": "讨论。"},
                         {"minutes": 5, "title": "P04｜全文总结（10—15分钟）", "activity": "归纳。"}],
            "summary": "后半部小结：互换观察记录。",
        })
        self.draft["closing"] = "全文总结：说清两次观察的条件。"
        self.assertTrue(self.review()["ok"])
        text = render_lesson(json.dumps(self.draft))
        self.assertIn("## 第2课 · 小组讨论（15分钟）", text)
        self.assertEqual((text.count("小结"), text.count("总结")), (2, 1))
        self.assertLess(text.index("互换观察记录。"), text.index("P04"))
        self.assertLess(text.index("P04"), text.index("说清两次观察的条件。"))

    def test_explicit_paragraph_boundaries_survive_with_no_markdown_injection(self):
        self.section["text"] = "河面结冰了。\r\n\r\n阳光下，冰渐渐融化。"
        self.assertTrue(self.review()["ok"])
        self.assertIn("河面结冰了。\n\n阳光下，冰渐渐融化。", render_lesson(json.dumps(self.draft)))
        self.section["text"] += "\n\n### 00–40 分钟"
        self.fails("Markdown 标题")

    def test_rewritten_numbers_are_compared_in_context_without_forcing_a_rewrite(self):
        self.draft["source"] = "in/user-1.pdf"
        self.section.update(kind="retell", text="三月十五号，" + self.section["text"],
                            evidence=[{"page": 2, "quote": "3月14号", "claim": "三月十五号"}])
        with patch("automation.workbench_lesson._load", return_value={2: "3月14号"}):
            report = self.review()
        self.assertTrue(report["ok"], report)
        warnings = "".join(report["warnings"])
        self.assertIn("“号”前的数字有变化", warnings)
        self.assertNotIn("“月”前的数字有变化", warnings)

    def test_answer_concentration_is_a_warning_not_a_forced_rewrite(self):
        self.draft["targets"]["questions"] = 10
        self.section["questions"].extend(
            {"ask": f"第{n}天的天气？", "choices": ["阴", "晴"], "answer": "B"} for n in range(8))
        report = self.review()
        self.assertTrue(report["ok"])
        self.assertEqual(report["stats"]["answer_counts"], {"A": 1, "B": 8})
        self.assertIn("有8道选B", "".join(report["warnings"]))
        for q in self.section["questions"][2::2]:
            q["answer"] = "A"
        self.assertNotIn("集中", "".join(self.review()["warnings"]))

    def test_quote_requires_actual_pdf_and_whole_page_span(self):
        self.section.update(kind="quote", page=1, end=2, text="Ice formed. Sun rose.")
        del self.draft["targets"]["lengths"]
        self.fails("source")
        self.book()
        self.section["text"] = "Ice formed.Sun rose."
        report = self.review()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["stats"]["quotes_matched"], 1)
        self.assertIn("原文节选（PDF 第1、2页）", render_lesson(json.dumps(self.draft)))
        self.section["text"] = "Sun rose."
        self.fails("不符")

    def test_forged_page_heading_wrong_number_scans_and_merged_numbers_rejected(self):
        self.book()
        del self.draft["targets"]["lengths"]
        self.section.update(kind="quote", page=2, text="Ice formed.")
        self.fails("不符")
        self.section["text"] = "Temperature: 10"
        self.fails("不符")
        self.section["page"] = 3
        self.fails("无可核对文字")
        self.section["page"] = 4
        self.fails("超出附件")

    def test_retelling_requires_anchors_and_checks_actual_text_order(self):
        self.book()
        self.section.update(kind="retell")
        self.fails("缺少依据")
        self.section.update(chronological=True, evidence=[
            {"page": 2, "quote": "Ice melted.", "claim": "冰渐渐融化"},
            {"page": 1, "quote": "Ice formed.", "claim": "河面结冰"},
        ])
        report = self.review()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["stats"]["order_pairs"], 1)
        self.assertEqual(report["stats"]["evidence_matched"], 2)
        self.assertIn("须复查人物", "".join(report["warnings"]))
        output = render_lesson(json.dumps(self.draft))
        self.assertIn("教学改写（PDF 第1、2页）", output)
        self.assertNotIn("Ice melted", output)
        self.section["text"] = "阳光下，冰渐渐融化。河面结冰了。"
        self.fails("先后")
        self.section["evidence"][0]["claim"] = "渐渐下雪"
        self.fails("找不到对应改写")

    def test_same_page_order_and_non_unique_anchor(self):
        self.book()
        self.section.update(kind="retell", chronological=True, evidence=[
            {"page": 2, "quote": "Ice melted.", "claim": "阳光"},
            {"page": 2, "quote": "Sun rose.", "claim": "冰渐渐融化"},
        ])
        self.fails("先后")
        self.section["evidence"][0]["claim"] = "冰"
        self.fails("唯一定位")

    def test_cannot_claim_a_quote_from_work_or_other_jobs_or_hardlinks(self):
        path = self.book()
        self.section.update(kind="quote", page=1)
        for wrong in ("work/test.pdf", "out/test.pdf", "in/../user-1.pdf", "in/user-1.txt", str(path)):
            self.draft["source"] = wrong
            self.fails("本任务")
        self.draft["source"] = "in/user-1.pdf"
        os.link(path, self.root / "work" / "link.pdf")
        self.fails("无法核对原书")

    def test_unsafe_formats_cannot_open_an_extra_fence_link_or_remote_image(self):
        for bad in ["坏\n```quiz\n额外问题", "![坏](链接.png)", "<img src=x>", "[文字](https://example.org)",
                    "坏\u202e", "\ud800"]:
            self.section["title"] = bad
            with self.subTest(bad=repr(bad)), self.assertRaises(ValueError):
                render_lesson(json.dumps(self.draft))
        self.section["title"] = "观察"
        for image in ("../原件.png", "https://example.org/test.png", "a).png", "sample.svg"):
            self.section["image"] = {"name": image, "caption": "图"}
            self.fails("文件名")
        self.section["image"] = {"name": "原画.png", "caption": "🎨" * 126}
        self.fails("250")

    def test_limits_duplicate_keys_and_cancellation(self):
        self.section["minutes"] = True
        self.fails("整数")
        self.section.update(minutes=15, kind="quote", page=1, end=33)
        self.fails("32")
        report = audit_lesson(self.root, '{"lessons":[],"lessons":[]}', lambda: False)
        self.assertIn("重复", report["errors"][0])
        with self.assertRaises(Cancelled):
            audit_lesson(self.root, json.dumps(self.draft), lambda: True)

    def test_one_isolated_read_for_all_requested_pages(self):
        self.draft["source"] = "in/user-1.pdf"
        self.section.update(kind="retell", evidence=[
            {"page": 3, "quote": "甲"}, {"page": 3, "quote": "乙"}, {"page": 9, "quote": "丙"}])
        with patch("automation.workbench_lesson._load", return_value={3: "甲乙", 9: "丙"}) as pages:
            report = self.review()
        self.assertTrue(report["ok"], report)
        self.assertEqual(pages.call_count, 1)
        self.assertEqual(pages.call_args.args[2], {3, 9})

    def test_rework_reuses_only_requested_pages_of_this_input_version_and_job(self):
        from automation.workbench_lesson import _load
        path = self.book()
        del self.draft["targets"]["lengths"]
        self.section.update(kind="quote", page=1, text="Ice formed.")
        cache = {}
        def check():
            return audit_lesson(self.root, json.dumps(self.draft), lambda: False, cache=cache)
        with patch("automation.workbench_lesson._load", wraps=_load) as reads:
            self.assertTrue(check()["ok"])
            self.assertTrue(check()["ok"])
            self.assertEqual(reads.call_count, 1)
            self.section.update(page=2, text="Sun rose.")
            self.assertTrue(check()["ok"])
            self.assertEqual(reads.call_args.args[2], {2})
            self.assertEqual(list(next(iter(cache.values()))), [2])
            other = self.root / "second"
            (other / "in").mkdir(parents=True)
            (other / "in/user-1.pdf").write_bytes(path.read_bytes())
            self.assertTrue(audit_lesson(other, json.dumps(self.draft), lambda: False, cache=cache)["ok"])
            self.assertEqual(reads.call_count, 3)
            self.assertTrue(check()["ok"])
            with pdf.open() as doc:
                doc.new_page()
                doc.new_page().insert_text((20, 40), "Changed.")
                path.write_bytes(doc.tobytes())
            self.assertFalse(check()["ok"])
            self.assertEqual(reads.call_count, 5)

    def test_delivery_binds_previews_and_reviewed_lesson_to_the_same_versions(self):
        self.book()
        tools = Tools(self.root, lambda: False)
        self.section["image"] = {"name": "河面.png", "caption": "第1页"}
        names = ["阅读.md", "河面.png"]
        def save():
            return tools.dispatch("audit_lesson", {"spec": json.dumps(self.draft), "name": names[0]})["success"]
        def preview(page):
            return tools.dispatch("pdf_figure", {"path": "in/user-1.pdf", "page": page, "name": names[1],
                                                 "box": [0, 0, 800, 300]})["success"]
        self.assertFalse(save())
        self.assertTrue(preview(1))
        self.assertTrue(save())
        self.assertFalse(tools.dispatch("deliver", {"names": [names[0]]})["success"])
        self.assertTrue(tools.dispatch("deliver", {"names": names})["success"])
        self.assertTrue(preview(2))
        with self.assertRaises(TaskError):
            tools.result("已更新")
        self.assertFalse(tools.dispatch("deliver", {"names": names})["success"])
        self.section["image"]["caption"] = "第2页"
        self.assertTrue(save())
        self.assertTrue(tools.dispatch("deliver", {"names": names})["success"])
        reply = tools.result("可使用")
        self.assertIn("![第2页](河面.png)", reply["content"])
        self.assertNotIn("![第1页]", reply["content"])
        self.assertEqual(reply["files"], names)
        # Even a same-length modification with a restored timestamp invalidates the review.
        output = self.root / "out" / names[0]
        previous = output.stat()
        output.write_bytes(output.read_bytes().replace(b"2", b"1"))
        os.utime(output, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        with self.assertRaises(TaskError):
            tools.result("完成")
        self.assertFalse(tools.dispatch("deliver", {"names": names})["success"])

    def test_failed_revision_cannot_return_an_older_result_or_retry_forever(self):
        tools = Tools(self.root, lambda: False)
        args = {"spec": json.dumps(self.draft), "name": "阅读.md"}
        self.assertTrue(tools.dispatch("audit_lesson", args)["success"])
        self.assertTrue(tools.dispatch("deliver", {"names": [args["name"]]})["success"])
        for _ in range(3):
            self.assertFalse(tools.dispatch("audit_lesson", {**args, "spec": "{}"})["success"])
        self.assertFalse(tools.dispatch("audit_lesson", args)["success"])
        with self.assertRaises(TaskError):
            tools.result("完成")
        self.assertFalse(tools.dispatch("deliver", {"names": [args["name"]]})["success"])

    def test_example_is_reproducible_as_an_attachment_or_inline(self):
        folder = Path(__file__).resolve().parents[1] / "artifacts/workbench-upgrade/lesson"
        spec = (folder / "example.json").read_text(encoding="utf-8")
        expected = (folder / "example.md").read_text(encoding="utf-8")
        tools = Tools(self.root, lambda: False)
        self.assertTrue(tools.dispatch("audit_lesson", {"spec": spec, "name": "示例.md"})["success"])
        self.assertTrue(tools.dispatch("deliver", {"names": ["示例.md"]})["success"])
        self.assertEqual((self.root / "out/示例.md").read_text(encoding="utf-8"), expected)
        self.assertIn(expected.strip(), tools.result("详见讲稿")["content"])
        tools.only_files = True
        self.assertEqual(tools.result("详见讲稿"), {"content": "详见讲稿", "files": ["示例.md"]})


if __name__ == "__main__":
    unittest.main()
