"""Synthetic current uploads, archived versions and native image references."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import io
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image, PngImagePlugin

from automation import workbench_execution as execution
from automation import workbench_native_inputs as native
from automation.workbench_tools import History


def row(role, content, *files):
    return {"role": role, "content": content, "files": list(files)}


def transparent():
    stream = io.BytesIO()
    tags = PngImagePlugin.PngInfo()
    tags.add_text("Description", "synthetic-metadata")
    image = Image.new("RGBA", (2100, 70), (32, 48, 64, 117))
    image.putpixel((0, 0), (100, 120, 150, 0))
    image.save(stream, "PNG", pnginfo=tags)
    return stream.getvalue()


class NativeInputs(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.task = Path(temp.name).resolve()
        self.root = self.task / "work"
        self.root.mkdir()
        (self.task / "in").mkdir()
        self.data = {}
        self.loads, self.pages = [], []

    def file(self, name, body):
        key = f"private-key-{len(self.data)}"
        self.data[key] = body
        return {"name": name, "size": len(body), "id": key, "mime": execution.FORMATS[execution.extension(name)]}

    def load(self, item, stream):
        self.loads.append(item["id"])
        stream.write(self.data[item["id"]])

    def send(self, latest, older=(), resumed=False, count=None, cancelled=lambda: False, manifest=None):
        def read(cursor):
            self.pages.append(cursor)
            return {"messages": older[cursor-1], "next_cursor": cursor+1 if cursor < len(older) else None}

        prepared = execution.prepare(latest, self.task, self.load, cancelled, demo=False)
        history = History(latest, 1 if older else None, read, self.load)
        job = {"messages": latest, "native_files": len(self.data) if count is None else count}
        if manifest is not None:
            job["native_manifest"] = manifest
        return native.inputs(self.task, self.root, job, prepared, history, resumed, cancelled)

    def test_resumed_manifest_preserves_version_numbers_without_requesting_old_text(self):
        a = self.file("原文.txt", b"original")
        b = self.file("原文.txt", b"new")
        manifest = [dict(number=3, role="user", files=[a]), dict(number=20, role="assistant", files=[b])]
        result = self.send([row("user", "继续")], [[row("user", "旧的要求")]], resumed=True, manifest=manifest)
        self.assertEqual(self.pages, [])
        self.assertEqual(self.loads, [a["id"], b["id"]])
        index = (self.root / native.INDEX).read_text(encoding="utf8")
        self.assertIn("第 3 条　user", index)
        self.assertIn("第 20 条　assistant", index)
        self.assertNotIn("旧的要求", index + str(result))

    def test_cold_manifest_restores_full_text_and_supplements(self):
        old = row("user", "旧的要求")
        old["supplements"] = [dict(text="修改意见", kind="steer")]
        self.send([row("user", "继续")], [[old, row("assistant", "旧稿")]], manifest=[])
        self.assertEqual(self.pages, [1])
        index = (self.root / native.INDEX).read_text(encoding="utf8")
        for part in ("旧的要求", "旧稿", "修改意见"):
            self.assertIn(part,index)

    def test_resumed_question_is_verbatim_without_old_text(self):
        raw = "  **继续修改**\n保留原文，不再缩写。  "
        result = self.send([row("user", "第一轮"), row("assistant", "过往回复"), row("user", raw)],
                           [[row("user", "旧页正文")]], resumed=True)
        self.assertEqual(self.pages, [])
        self.assertEqual(result, [{"type": "text", "text": raw, "text_elements": []}])
        self.assertEqual(list((self.root / "in").iterdir()), [])

    def test_full_cold_history_in_order_and_no_duplicate_transfers(self):
        prompt = "只改最后一段"
        old = row("user", "最早的要求", self.file("AGENTS.md", b"not instructions"))
        draft = row("assistant", "第一版", self.file("初稿.txt", b"v1"))
        revised = row("assistant", "第二版", self.file("初稿.txt", b"v2"))
        revised["defer_files"] = True
        long_text = "开始" + "文" * 59000 + "结束"
        older = [[row("user", "新版要求"), revised], [old, draft]]
        latest = [row("user", "补充说明"), row("assistant", long_text, self.file("初稿.txt", b"v3")),
                  row("user", prompt, self.file("本轮.txt", b"new"))]
        result = self.send(latest, older)
        self.assertEqual(self.pages, [1, 2])
        self.assertEqual(Counter(self.loads), Counter(self.data.keys()))
        self.assertEqual(result[0]["text"], prompt)
        self.assertIn(native.INDEX, result[1]["text"])
        self.assertIn("in/000005.txt\t本轮.txt", result[1]["text"])
        index = (self.root / native.INDEX).read_text(encoding="utf-8")
        self.assertIn(long_text, index)
        self.assertNotIn(prompt, index)
        self.assertNotIn("private-key-", index + str(result))
        self.assertLess(index.index("最早的要求"), index.index("新版要求"))
        self.assertLess(index.index("第二版"), index.index("补充说明"))
        originals = sorted(p for p in (self.root / "in").iterdir() if p.name != Path(native.INDEX).name)
        self.assertEqual([p.read_bytes() for p in originals], list(self.data.values()))
        self.assertNotIn("AGENTS.md", [p.name for p in originals])
        self.assertIn("in/000001.md\tAGENTS.md", index)

    def test_resumed_versions_are_available_without_replaying_the_transcript(self):
        older = [[row("user", "不要重复发送", self.file("原文.txt", b"v1")),
                  row("assistant", "也不要重发", self.file("原文.txt", b"v2"))]]
        result = self.send([row("user", "读第一版")], older, resumed=True)
        index = (self.root / native.INDEX).read_text(encoding="utf-8")
        self.assertNotIn("不要", index + str(result))
        self.assertIn("in/000001.txt\t原文.txt", index)
        self.assertIn("in/000002.txt\t原文.txt", index)
        self.assertIn(native.INDEX, result[1]["text"])

    def test_verified_prior_input_reuses_only_identical_authorized_bytes(self):
        item = self.file("old.txt", b"v1")
        old = dict(row("user", "old", item), defer_files=True)
        latest = [old, row("assistant", "old"), row("user", "continue")]
        job = dict(messages=latest, native_files=1, selected_files=[item["id"]])
        cache = {}
        def materialize(root, previous, verified):
            return native.inputs(self.task, root, job, [dict(m, files=[]) for m in latest],
                History(latest, None, None, self.load), True, lambda:False, prior=previous, cache=cache, verified=verified)
        materialize(self.root, None, cache)
        self.assertIn("教师选定", (self.root / native.INDEX).read_text(encoding="utf8"))
        self.assertEqual(self.loads, [item["id"]])
        for name in ("valid","edited","validator"):
            target = self.task / name
            target.mkdir()
            if name == "edited":
                (self.root / "in/000001.txt").write_bytes(b"X1")
            if name == "validator":
                (self.root / "in/000001.txt").write_bytes(b"v1")
                cache[item["id"]]["meta"][-1] = "previous"
            self.loads.clear()
            with patch.object(native,"helper") as check:
                materialize(target, self.root, {})
                self.assertEqual(check.call_count, int(name!="valid"))
            self.assertEqual(self.loads, [] if name=="valid" else [item["id"]])
            self.assertEqual((target / "in/000001.txt").read_bytes(), b"v1")

    def test_cold_history_parallel_downloads_preserve_order_and_warm_cache(self):
        files = [self.file("same.txt", str(i).encode()) for i in range(8)]
        latest = [dict(row("user", "old", *files), defer_files=True), row("user", "again")]
        prepared = [dict(m, files=[]) for m in latest]
        job = dict(messages=latest, native_files=len(files))
        barrier = threading.Barrier(4, timeout=4)
        def load(item, stream):
            barrier.wait()
            self.load(item, stream)
        def batch(receive, pairs):
            with ThreadPoolExecutor(max_workers=4) as pool:
                tasks = [pool.submit(receive, *pair) for pair in reversed(list(pairs))]
                for future in tasks:
                    future.result()
        history = History(latest, None, None, load)
        history.batch = batch
        cache = {}
        native.inputs(self.task, self.root, job, prepared, history, True, lambda: False, verified=cache)
        self.assertEqual(Counter(self.loads), Counter(self.data.keys()))
        warm = self.task / "warm"
        warm.mkdir()
        self.loads.clear()
        history.batch = lambda *_: self.fail("warm history should require no download")
        verified = {}
        native.inputs(self.task, warm, job, prepared, history, True, lambda: False,
                      prior=self.root, cache=cache, verified=verified)
        self.assertEqual(self.loads, [])
        self.assertEqual(verified, cache)
        for root in (self.root, warm):
            self.assertEqual([(root / f"in/{n+1:06}.txt").read_bytes() for n in range(8)],
                             list(self.data.values()))

    def test_current_images_preserve_original_pixels_orientation_and_metadata(self):
        jpg = io.BytesIO()
        exif = Image.Exif()
        exif[274] = 6
        exif[270] = "synthetic-metadata"
        Image.new("RGB", (100, 50), "blue").save(jpg, "JPEG", exif=exif)
        latest = [row("assistant", "旧图", self.file("旧版.png", transparent())),
                  row("user", "改绘", self.file("参考.png", transparent()), self.file("方向.jpg", jpg.getvalue()))]
        result = self.send(latest, resumed=True)
        self.assertEqual([item["type"] for item in result], ["text", "text", "localImage", "localImage"])
        for item, expected in zip(result[2:], [transparent(), jpg.getvalue()]):
            self.assertEqual(item["detail"], "original")
            self.assertEqual((self.root / item["path"]).read_bytes(), expected)

    def test_all_nine_originals_are_direct_inputs(self):
        files = [self.file(f"{i}.png", transparent()) for i in range(9)]
        result = self.send([row("user", "", *files)])
        self.assertEqual(sum(item["type"] == "localImage" for item in result), 9)
        self.assertEqual(len(list((self.root / "in").glob("*.png"))), 9)
        self.assertIn("in/000009.png", result[1]["text"])

    def test_invalid_historical_attachment_blocks_reference_generation(self):
        old = self.file("旧版.pdf", b"not a PDF")
        with self.assertRaises(execution.TaskError):
            self.send([row("user", "改图", self.file("本轮.png", transparent()))], [[row("user", "旧", old)]])

    def test_cold_index_includes_exact_supplements_between_turns(self):
        first = row("user", "ORIG01")
        first["supplements"] = [
            {"kind": "answer", "question": "哪天", "text": "  VALUE37\n  周二"},
            {"kind": "steer", "text": "ADD91"},
        ]
        self.send([row("user", "继续")], [[first, row("assistant", "完成"), row("user", "TWO02")]])
        index = (self.root / native.INDEX).read_text(encoding="utf-8")
        markers = ["ORIG01", "哪天", "  VALUE37\n  周二", "ADD91", "完成", "TWO02"]
        self.assertTrue(all(index.count(marker) == 1 for marker in markers))
        self.assertEqual(sorted(markers, key=index.index), markers)

    def test_bad_count_rejected_before_loading_old_versions(self):
        old = self.file("历史.txt", b"old")
        with self.assertRaises(execution.TaskError):
            self.send([row("user", "读早期版本")], [[row("assistant", "旧", old)]], count=0)
        self.assertEqual(self.loads, [])

    def test_file_and_byte_limits_apply_per_message(self):
        a = self.file("甲.txt", b"1111")
        b = self.file("乙.txt", b"2222")
        with patch.object(native, "LIMIT", 4), patch.object(native, "MAX_FILES", 1):
            self.send([row("user", "第二", b)], [[row("user", "第一", a)]])
        self.assertEqual(len(self.loads), 2)

    def test_oversized_history_message_is_rejected(self):
        a = self.file("甲.txt", b"1111")
        b = self.file("乙.txt", b"2222")
        with patch.object(native, "LIMIT", 7), self.assertRaises(execution.TaskError):
            self.send([row("user", "继续")], [[row("user", "过大", a, b)]])

    def test_cancelled_lease_stops_before_paging(self):
        with self.assertRaises(execution.Cancelled):
            self.send([row("user", "查看")], [[row("user", "暂停")]], cancelled=lambda: True)
        self.assertEqual(self.pages, [])


if __name__ == "__main__":
    unittest.main()
