"""Offline hosted-tool boundary tests. Synthetic CLI, filesystem and image only."""
import base64
import io
import json
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from automation import workbench_native as native


def thread_id():
    stamp = f"{int(time.time() * 1000):012x}"
    return stamp[:8] + "-" + stamp[8:] + "-7000-8888-aaaaaaaaaaaa"


def stream(thread, kind):
    tool = ({"type": "web_search", "call_id": "one"} if kind == "search" else
            {"type": "tool_call", "tool": "image_generation"})
    return [
        {"type": "thread.started", "thread_id": thread},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "status", "phase": "commentary"}},
        {"type": "item.started", "item": {"id": "item_1", **tool}},
        {"type": "item.completed", "item": {"id": "item_1", **tool}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "https://example.org",
                                             "phase": "final_answer"}},
        {"type": "turn.completed"},
    ]


def child(events):
    raw = b"".join(json.dumps(event).encode() + b"\n" for event in events)
    return SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(raw), wait=lambda timeout: 0)


class NativeTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root / "work").mkdir()
        self.home = self.root / "mock-home"
        self.home.mkdir()
        self.id = thread_id()
        self.generated = native._Generated(self.home)

    def test_only_hosted_search_with_declared_effort(self):
        skill = self.home / "skills" / "custom" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("must not load")
        for effort in ("medium", "ultra", "persistent"):
            args = native._command("codex.exe", self.root, self.home, self.root / "catalog.json",
                                   "gpt-6.3-astra", effort, "search", [])
            for arg in ("--ignore-user-config", "--no-subagents", "--ignore-rules", "--ephemeral",
                        "--strict-config", "--json", "gpt-6.3-astra", f'model_reasoning_effort="{effort}"',
                        'web_search="live"', "features.image_generation=false", 'approval_policy="never"',
                        'permissions.hosted.filesystem.:root="none"', "permissions.hosted.network.enabled=false",
                        "features.shell_tool=false", "features.plugins=false", "features.hooks=false",
                        "features.apps=false", "features.view_image=false", "skills.bundled.enabled=false"):
                self.assertIn(arg, args)
            self.assertIn(skill.as_posix(), str(args))
            self.assertNotIn("must not load", str(args))
            self.assertNotIn("developer_instructions=", str(args))
            self.assertNotIn("--image", args)
        refs = native._references(self.root, ["data:image/png;base64," + base64.b64encode(b"sample").decode()])
        image_args = native._command("cli", self.root, self.home, self.root / "catalog.json",
                                     "test", "max", "image", refs)
        self.assertIn('web_search="disabled"', image_args)
        self.assertNotIn("developer_instructions=", str(image_args))
        self.assertIn("features.image_generation=true", image_args)
        self.assertEqual(image_args[-4:], ["--image", refs[0].name, "--", "-"])
        self.assertEqual(refs[0].read_bytes(), b"sample")

    def test_catalog_removes_local_tools_and_forbids_model_substitution(self):
        raw = json.dumps({"models": [{"slug": "choice", "apply_patch_tool_type": "freeform",
                                      "shell_type": "unified_exec", "tool_mode": "code_mode_only"}]}).encode()
        with patch.object(native, "communicate", return_value=raw):
            catalog = native._catalog("cli", self.root, "choice", lambda: False)
            row, = json.loads(catalog.read_text())["models"]
            self.assertEqual(row["shell_type"], "disabled")
            self.assertIsNone(row["apply_patch_tool_type"])
            self.assertIsNone(row["tool_mode"])
            with self.assertRaises(native.TaskError):
                native._catalog("cli", self.root, "other", lambda: False)

    def test_search_rejects_attachments_and_private_fields_before_start(self):
        self.assertFalse(native.PRIVATE_QUERY.search("核对 https://www.iana.org/help/example-domains"))
        with patch.object(native, "available") as available:
            for text, images in (("public", ["data:image/png;base64,WA=="]), ("data:image/png;base64,X", []),
                                 ("a@example.com", []), ("13812345678", []), ("密码:123", []),
                                 ("work/essay.txt", []), ("C:\\Users\\someone\\test", [])):
                with self.assertRaisesRegex(native.TaskError, "公开问题"):
                    native.run(self.root, "model", "high", "search", text, images, lambda: False)
            available.assert_not_called()
        with self.assertRaises(native.Cancelled):
            native.run(self.root, "model", "ultra", "image", "test", [], lambda: True)

    def test_complete_search_and_only_final_answer(self):
        events = stream(self.id, "search")
        result = native._response(child(events), "query", "search", self.generated)
        self.assertEqual(result, {"text": "https://example.org"})
        for mutated in (events[:-1], events[:3] + events[5:], events[:4] + events[5:],
                        events[:3] + [{"type": "item.started", "item": {"type": "command_execution"}}] + events[3:],
                        events[:5] + [events[5]] + events[5:], events + [{"type": "turn.failed"}],
                        events[:3] + [{"type": "model.rerouted"}] + events[3:]):
            with self.assertRaises((ValueError, KeyError)):
                native._response(child(mutated), "query", "search", self.generated)
        events[5]["item"]["text"] = "No source"
        with self.assertRaises(ValueError):
            native._response(child(events), "query", "search", self.generated)

    def test_image_receipt_is_bound_to_fresh_thread_and_cleaned(self):
        result = native._response(child(stream(self.id, "image")), "test", "image", self.generated)
        self.assertNotIn("https://", result["text"])
        folder = self.generated.folder
        folder.mkdir(parents=True)
        name = "call_" + "1" * 32 + ".png"
        other = folder.parent / "other"
        other.mkdir()
        (other / name).write_bytes(b"another job")
        (folder / name).write_bytes(b"synthetic")
        with patch.object(native, "helper") as check:
            rel = self.generated.collect(self.root, lambda: False)
            self.assertTrue(rel.startswith("work/generated-") and rel.endswith(".png"))
            self.assertEqual((self.root / rel).read_bytes(), b"synthetic")
            self.assertEqual(check.call_args.args[1], {"action": "inspect", "paths": [rel]})
        self.generated.cleanup()
        self.assertFalse(folder.exists())
        self.assertEqual((other / name).read_bytes(), b"another job")

    def test_bad_thread_or_unsafe_image_cannot_be_collected(self):
        for value in ("../user", "00000000-0000-7000-8000-000000000000"):
            with self.assertRaises(ValueError):
                native._response(child(stream(value, "image")), "test", "image", self.generated)
        folder = self.home / "generated_images" / self.id
        folder.mkdir(parents=True)
        with self.assertRaises(ValueError):
            self.generated.bind(self.id)
        self.generated.cleanup()
        self.assertTrue(folder.exists())
        folder.rmdir()
        self.generated.bind(self.id)
        folder.mkdir()
        for i in (1, 2):
            (folder / ("call_" + str(i) * 32 + ".png")).write_bytes(b"synthetic")
        with self.assertRaises(native.TaskError):
            self.generated.collect(self.root, lambda: False)
        self.generated.cleanup()


if __name__ == "__main__":
    unittest.main()
