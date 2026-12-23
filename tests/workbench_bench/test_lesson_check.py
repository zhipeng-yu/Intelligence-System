"""In-memory examples for the optional, read-only second pass."""
import json
import unittest

from automation.workbench_lesson import render_lesson
from tests.workbench_bench.lesson_check import UNKNOWN, inspect_text


class LessonCheck(unittest.TestCase):
    def test_exported_markdown_and_answer_examples(self):
        labels = [dict(kind="quote", text="原文。", page=11),
                  dict(kind="retell", text="这是改写。"), dict(kind="original", text="原创段。")]
        sections = [dict(minutes=5, questions=[
            dict(ask="哪一项？", choices=["甲", "乙", "丙"], answer=letter),
            dict(ask="怎么想？", answer="答案：A 只是一种例子", open=True),
            dict(ask="找关键词。", answer="甲"),
        ], **label) for label, letter in zip(labels * 3, "ABC" * 3)]
        text = render_lesson(json.dumps({"targets": {"questions": 27}, "lessons": [{"sections": sections}]}))
        result = inspect_text(text)
        self.assertEqual(result["分段标注"], ["引文", "改写", "原创"] * 3)
        self.assertEqual(result["分段汉字数"], [2, 4, 3] * 3)
        self.assertTrue(result["九段均有至少三题"] is True)
        self.assertEqual(result["可识别题数"], 27)
        self.assertEqual(result["明示开放题"], 9)
        self.assertEqual(result["单选分布"], {"A": 3, "B": 3, "C": 3})
        self.assertFalse(result["旧检查与独立结果一致"]["单选分布"])

    def test_missing_or_invalid_answers_are_unknown(self):
        for text in ["请读下一句。答案：A。", "1. 选择题？ A. 甲 B. 乙",
                     "```quiz\n哪一项？\nA. 甲\nB. 乙\n答案：C\n```",
                     "```quiz\n哪一项？\nA. 甲\nB. 乙\n答案：B"]:
            with self.subTest(text=text):
                result = inspect_text(text)
                self.assertEqual(result["来源标注"], UNKNOWN)
                self.assertEqual(result["单选分布"], UNKNOWN)
                self.assertEqual(result["九段均有至少三题"], UNKNOWN)

    def test_natural_markdown(self):
        text = ("**课堂改写**\r\n一家人。\r\n1. 单选题。A. 甲 B. 乙 答案：B\r\n"
                "2. 找依据。谁离开了？\r\n3. 开放题。说说你的想法。")
        result = inspect_text(text)
        self.assertEqual(result["来源标注"], "改写")
        self.assertEqual(result["可识别题数"], 3)
        self.assertEqual(result["单选分布"], {"B": 1})
        self.assertEqual(result["原文逐页吻合"], UNKNOWN)

    def test_repeated_prefixes_summarized_without_hiding_the_defect(self):
        text = ("## 第1课\n### 00–12 分钟 · 起步（00—12分钟）\n"
                "**教学改写（PDF 第12、14页）**\n\n春天到了。\n\n"
                "```quiz\n1. 什么季节？\nA. A. 春\nB. B. 秋\n答案：A　有春字。\n```\n"
                "### 12–60 分钟 · 分析（12—60分钟）\n## 第2课\n### 00–60 分钟\n")
        result = inspect_text(text)
        self.assertEqual(result["重复选项前缀行数"], 2)
        self.assertEqual(result["单选分布"], {"A": 1})
        self.assertEqual(result["各课分钟"], [60, 60])
        self.assertEqual(result["重复标注时段"], 2)
        self.assertEqual(inspect_text(text.replace("A. A.", "A. B."))["单选分布"], UNKNOWN)
        self.assertEqual(inspect_text(text.replace("12—60", "12—55"))["各课分钟"], UNKNOWN)
