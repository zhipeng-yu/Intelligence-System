"""Offline checks for task manifests, answer evidence and timing denominators."""
import json
import tempfile
import unittest
from pathlib import Path

import pymupdf as pdf
from docx import Document
from PIL import Image

from tests.workbench_bench import cases, evaluate
from tests.workbench_bench.runner import blind, export, paired, score


class Benchmark(unittest.TestCase):
    def test_repeated_same_heading_span_is_one_section_but_conflicts_still_fail(self):
        from tests.workbench_bench.checks import matching_spans
        start = "### 00–20 分钟 起步（00—20分钟）"
        end = "### 20–60 分钟 练习"
        self.assertTrue(matching_spans(start+"\n"+end, 60))
        self.assertTrue(matching_spans(start+"\nP23—24分屏讲解\n"+end, 60))
        self.assertFalse(matching_spans(start+"\n"+start+"\n"+end, 60))
        self.assertFalse(matching_spans(start.replace("—20", "—21")+"\n"+end, 60))

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.tasks = {c["id"]: c for c in cases()}

    def record(self, folder, n, text="7组", **kwargs):
        p = self.root / folder / str(n)
        p.mkdir(parents=True)
        (p / "回复.md").write_text(text, "utf-8")
        row = {"id": n, "status": "completed", **kwargs}
        (p / "done.json").write_text(json.dumps(row), "utf-8")

    def checked(self, n, text, files=()):
        return all(evaluate(self.tasks[n], text, files)["checks"].values())

    def test_suite_and_unseen_export(self):
        self.assertEqual(list(self.tasks), list(range(1, 51)))
        self.assertEqual(len({c["prompt"] for c in self.tasks.values()}), 50)
        for n, case in self.tasks.items():
            self.assertTrue(case["review"])
            # No task should be scored as usable with an empty answer.
            self.assertFalse(self.checked(n, ""), n)
        rows = export(self.root / "test")
        self.assertEqual(len(rows), 46)
        for row in rows:
            self.assertFalse(set(row) - {"id", "prompt", "files", "previous"})
            self.assertTrue(all(Path(f).is_file() for f in row["files"]))
            if "previous" in row:
                self.assertLess(row["previous"], row["id"])
                self.assertIn(row["previous"], self.tasks)
        with pdf.open(self.root / "test" / "input" / "登记册.pdf") as doc:
            self.assertEqual(len(doc), 104)
            self.assertIn("36", doc[-1].get_text())
        with self.assertRaises(FileExistsError):
            export(self.root / "test")

    def test_quotes_timing_and_questions(self):
        self.assertTrue(self.checked(15, "0—10分钟 PPT 1—2｜立方厘米\n10—40分钟 误区 出口题"))
        self.assertFalse(self.checked(15, "0—10分钟 立方厘米\n9—40分钟 误区 出口题"))
        self.assertTrue(self.checked(27, "\n".join(f"{i}. 试题 答案：{v}" for i, v in enumerate("ABCABC", 1))))
        self.assertFalse(self.checked(27, "\n".join(f"{i}. 试题 答案：B" for i in range(1, 7))))
        self.assertFalse(self.checked(42, "4月8日南楼午读会 紫葡萄"))
        self.assertTrue(self.checked(42, "4月8日南楼午读会"))
        self.assertFalse(self.checked(7, "She goes to school every day. 因为是第三人称。"))

    def test_independent_lesson_evidence(self):
        source = self.root / "source.pdf"
        with pdf.open() as book:
            for _ in range(11):
                book.new_page()
            book[-1].insert_text((60, 60), "Paper boat.")
            book.save(source)
        case = {**self.tasks[2], "files": [str(source)]}
        archived = "### 0—60分钟\n**原文选段**（PDF 第 11 页）\n> Paper\n>\n> boat."
        self.assertTrue(evaluate(case, archived)["checks"]["quotes_on_page"])
        self.assertFalse(evaluate(case, archived.replace("boat", "cat"))["checks"]["quotes_on_page"])
        updated = ("### 00–60 分钟\n\n**教学改写（PDF 第11页）**\n\n一条纸船。\n\n"
                   "```quiz\n1. 谁？\nA. 甲\nB. 乙\n答案：A\n```\n"
                   "```quiz\n2. 在哪？\n答案：湖上\n```\n"
                   "```quiz\n3. 开放题 · 为什么？\n答案：结合细节\n```\n")
        evidence = evaluate(case, updated)["evidence"]
        self.assertEqual(evidence["cjk"], [4])
        self.assertEqual(evidence["questions_ok"], 1)
        self.assertEqual(evidence["answers"], {"A": 1})

    def test_verifies_real_bytes_not_file_claims(self):
        picture = self.root / "1080x1920.png"
        Image.new("RGB", (1600, 900), "white").save(picture)
        self.assertFalse(self.checked(32, "已制作1080×1920", [picture]))
        self.assertTrue(self.checked(33, "", [picture]))
        picture.write_bytes(b"not an image")
        self.assertFalse(self.checked(33, "", [picture]))
        doc = Document()
        doc.add_paragraph("6月8日 西门")
        cell = doc.add_table(rows=1, cols=1).cell(0, 0)
        cell.text = "东门"
        path = self.root / "result.docx"
        doc.save(path)
        self.assertFalse(self.checked(43, "已全部修改", [path]))
        cell.text = "西门"
        doc.save(path)
        self.assertTrue(self.checked(43, "", [path]))
        self.assertFalse(self.checked(48, "", [path]))

    def test_unknowns_dont_become_zero_or_warm(self):
        self.record("a", 8, turn={"status": "completed", "durationMs": 400}, private_note="DO-NOT-COPY")
        self.record("a", 9, status="failed")
        result = score(self.root / "a", "codex", "local")
        self.assertEqual(result["covered"], 2)
        self.assertEqual(result["rows"][0]["start"], "unknown")
        self.assertIsNone(result["rows"][0]["firstVisibleMs"])
        self.assertIsNone(result["rows"][0]["toolMs"])
        self.assertNotIn("DO-NOT-COPY", json.dumps(result))
        self.assertEqual(sum(group["failed"] for group in result["groups"]), 1)
        with self.assertRaises(ValueError):
            score(self.root / "a", "web", "official")

    def test_only_like_for_like_pairs(self):
        common = dict(events=[{"event": "warm", "hit": True}], downloadedMs=111,
                      firstVisibleMs=66, model="test", effort="medium")
        for n in [8, 9]:
            self.record("a", n, **common)
        self.record("b", 8, **{**common, "downloadedMs": 90})
        self.record("b", 9, **{**common, "events": [{"event": "warm", "hit": False}]})
        a = score(self.root / "a", "baseline", "local")
        b = score(self.root / "b", "optimized", "local")
        comparable, different = paired(a, b)
        self.assertEqual(comparable["totalMs"], -21)
        self.assertEqual(different["excluded"], ["start"])
        self.assertEqual(len(b["groups"]), 2)

    def test_blind_packet_removes_absolute_local_links_and_citations(self):
        for name in ["a", "b"]:
            self.record(name, 8, '[讲稿](<C:/demo/private/稿件.md>)\n:codex-file-citation{path="C:/demo/ref"}',
                        files=[{"name":"稿件.md"}])
            (self.root/name/"8"/"稿件.md").write_text("练习", "utf8")
        blind([self.root/"a", self.root/"b"], self.root/"packet")
        text = (self.root/"packet/review/08-A/回复.txt").read_text("utf8")
        self.assertEqual(text.strip(), "[讲稿](附件1.md)")

    def test_blind_review_no_key_or_scores_in_review_folder(self):
        self.record("a", 8, "7组")
        self.record("b", 8, "6组")
        self.record("b", 9)
        blind([self.root / "a", self.root / "b"], self.root / "blind")
        review = self.root / "blind" / "review"
        self.assertFalse((review / "key.json").exists())
        sheet = json.loads((review / "评分表.json").read_text("utf-8"))
        self.assertEqual(len(sheet), 2)
        self.assertTrue(all(s["可直接使用"] is None for s in sheet))
        self.assertCountEqual([(review / s["编号"] / "回复.txt").read_text("utf-8") for s in sheet], ["6组", "7组"])

    def test_manifest_disallows_paths_and_inconsistent_measurements(self):
        self.record("a", 8, files=[{"name": "../x.txt"}])
        self.record("b", 8, firstVisibleMs=601, downloadedMs=500)
        for folder in ("a", "b"):
            with self.assertRaises(ValueError):
                score(self.root / folder, "fixture", "local")
        self.record("c", 8, files=[{"name": "lost.txt", "size": 15}])
        self.assertFalse(score(self.root / "c", "fixture", "local")["rows"][0]["completed"])
