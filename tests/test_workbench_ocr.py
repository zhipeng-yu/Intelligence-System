"""Offline checks for the optional Windows Chinese OCR helper, using only in-memory images."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from PIL import Image, ImageDraw, ImageFont

from automation.workbench_execution import TaskError, clean_environment, communicate


@unittest.skipUnless(os.name == "nt", "Windows OCR")
class OcrTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        windows = Path(os.environ["SystemRoot"])
        self.shell = windows / "System32/WindowsPowerShell/v1.0/powershell.exe"
        self.helper = Path(__file__).resolve().parents[1] / "automation/workbench_ocr.ps1"

    def recognize(self, data):
        cmd = [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", self.helper]
        raw = communicate(self.root, cmd, clean_environment(self.root), data, lambda: False, 15, "ocr")
        return json.loads(raw.decode("utf-8"))

    def test_chinese_and_time_positions(self):
        probe = ("$lang = [Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]"
                 "::new('zh-Hans-CN'); if (-not [Windows.Media.Ocr.OcrEngine,Windows.Foundation,"
                 "ContentType=WindowsRuntime]::IsLanguageSupported($lang)) { exit 2 }")
        check = subprocess.run([self.shell, "-NoProfile", "-NonInteractive", "-Command", probe],
                               cwd=self.root, env=clean_environment(self.root), capture_output=True,
                               creationflags=subprocess.CREATE_NO_WINDOW, timeout=15)
        if check.returncode:
            self.skipTest("Chinese OCR package not installed")
        image = Image.new("RGB", (1100, 500), "white")
        out = io.BytesIO()
        image.save(out, "PNG")
        self.assertEqual(self.recognize(out.getvalue()), [])
        font = ImageFont.truetype("msyh.ttc", 72)
        draw = ImageDraw.Draw(image)
        draw.text((70, 40), "校园朗读会", font=font, fill="black")
        draw.text((130, 270), "15:30—16:30", font=font, fill="black")
        out = io.BytesIO()
        image.save(out, "PNG")
        rows = self.recognize(out.getvalue())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "校园朗读会")
        self.assertRegex(rows[1]["text"], r"15[:：]30.*16[:：]30")
        for row, expected in zip(rows, ((250, 90), (350, 320))):
            self.assertEqual(set(row), {"text", "box"})
            self.assertTrue(all(type(value) is int for value in row["box"]))
            x, y, w, h = row["box"]
            self.assertTrue(0 <= x < expected[0] < x + w <= image.width)
            self.assertTrue(0 <= y < expected[1] < y + h <= image.height)

    def test_reject_paths_non_png_and_oversized_data(self):
        buffer = io.BytesIO()
        Image.new("RGB", (500, 2001), "white").save(buffer, "PNG")
        valid = io.BytesIO()
        Image.new("RGB", (300, 100), "white").save(valid, "PNG")
        for data in (str(self.helper).encode(), b"not a PNG", buffer.getvalue(),
                     valid.getvalue() + bytes(20 * 1024 * 1024)):
            with self.subTest(size=len(data)), self.assertRaisesRegex(TaskError, "ocr"):
                self.recognize(data)
