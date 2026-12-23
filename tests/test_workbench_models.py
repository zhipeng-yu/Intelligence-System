"""Synthetic stdio only. No installed Codex, account or network required."""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock

from automation.workbench_models import discover, validate_catalog


FAKE_CLI = r"""
import json, sys, time
from pathlib import Path

def read(method):
    request = json.loads(sys.stdin.buffer.readline())
    assert request["method"] == method
    return request

def send(payload):
    print(json.dumps(payload), flush=True)

pages = json.loads(Path("pages").read_text("utf-8"))
init = read("initialize")
assert init["params"]["clientInfo"]["name"]
send({"id": init["id"], "result": {"userAgent": "offline"}})
assert "id" not in read("initialized")
cursor = None
for page in pages:
    req = read("model/list")
    assert req["params"].get("cursor") == cursor and not req["params"]["includeHidden"]
    assert req["params"]["limit"] > 0
    print("ignored startup noise", flush=True)
    send({"method": "notification"})
    send({"id": "unrelated", "error": {}})
    if page == "partial":
        Path("started").touch()
        print('{"id":', end="", flush=True)
        time.sleep(20)
    if page == "large":
        print("x" * (3 * 1024 * 1024), flush=True)
    if page == "error":
        send({"id": req["id"], "error": {"message": "private error"}})
        break
    send({"id": req["id"], "result": page})
    cursor = page.get("nextCursor")
"""


def model(**overrides):
    return {"model": "fake.new", "id": "alias", "displayName": "教学模型",
            "isDefault": True, "hidden": False, "defaultReasoningEffort": "high",
            "supportedReasoningEfforts": [{"reasoningEffort": "high", "description": "private"},
                                          {"reasoningEffort": "ultra"}], **overrides}


def page(*items, cursor=None):
    return {"data": list(items), "nextCursor": cursor}


class ModelDiscoveryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        self.child = None

    def run_pages(self, *pages, timeout=4, cancelled=lambda: False):
        (self.root / "pages").write_text(json.dumps(pages), encoding="utf-8")
        job = Mock()

        def contain(child):
            self.child = child
            return job

        try:
            return discover([sys.executable, "-I", "-B", "-c", FAKE_CLI], self.root, self.env,
                            cancelled, timeout, contain=contain)
        finally:
            job.Close.assert_called_once_with()
            self.assertIsNotNone(self.child.poll())
            self.assertTrue(self.child.stdout.closed and self.child.stdin.closed)

    def test_complete_catalog_filters_hidden_and_uses_cli_selector_and_model_specific_efforts(self):
        entries = self.run_pages(
            page(model(hidden=True), model(isDefault=False), cursor="next"),
            page(model(model="fake-lite", displayName="简版", supportedReasoningEfforts=[])))
        self.assertEqual(entries, [
            {"id": "fake.new", "name": "教学模型", "is_default": False,
             "efforts": ["high", "ultra"], "default_effort": "high"},
            {"id": "fake-lite", "name": "简版", "is_default": True,
             "efforts": [], "default_effort": "default"},
        ])

    def test_preferred_hidden_uses_first_visible_default(self):
        entries = self.run_pages(page(model(hidden=True), model(isDefault=False)))
        self.assertTrue(entries[0]["is_default"])

    def test_never_publish_partial_empty_ambiguous_or_invalid_catalog(self):
        first = page(model(), cursor="next")
        for pages in [(page(),), (page(model(hidden=True)),), (first,), (first, "error"),
                      (first, page(cursor="next")), (first, page(model(isDefault=False))),
                      (page(model(), model(model="different")),), ({"data": [model()]},),
                      (page(model(defaultReasoningEffort="low")),),
                      (page(model(supportedReasoningEfforts=[], defaultReasoningEffort=None)),),
                      (page(model(supportedReasoningEfforts=[{}])),), ("large",)]:
            with self.subTest(pages=pages):
                with self.assertRaises(ValueError) as error:
                    self.run_pages(*pages)
                self.assertNotIn("private error", str(error.exception))

    def test_cached_snapshot_obeys_same_bounds_and_rejects_extra_data(self):
        item = {"id": "abc", "name": "模型", "is_default": True,
                "efforts": ["high"], "default_effort": "high"}
        self.assertEqual(validate_catalog([item]), [item])
        for patch in [{"name": "abc\nX"}, {"name": "x" * 101}, {"id": "default"},
                      {"id": "--model"}, {"id": "a" * 65}, {"is_default": 1},
                      {"is_default": False}, {"other": "private"},
                      {"efforts": ["high", "default"]}, {"efforts": ["high", "high"]},
                      {"efforts": ["high", "ultra\n"]}, {"efforts": ["high", "a" * 33]},
                      {"efforts": ["high"] + ["x%d" % i for i in range(16)]}]:
            with self.subTest(patch=patch):
                with self.assertRaises(ValueError):
                    validate_catalog([{**item, **patch}])
        with self.assertRaises(ValueError):
            validate_catalog([item] + [{**item, "id": str(i), "is_default": False} for i in range(128)])

    def test_hung_partial_response_is_reaped_on_cancellation_and_deadline(self):
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.run_pages("partial", cancelled=(self.root / "started").exists)
        with self.assertRaises(TimeoutError):
            self.run_pages("partial", timeout=0.25)
        (self.root / "started").unlink()
        with self.assertRaises(TimeoutError):
            self.run_pages("partial", timeout=None, cancelled=(self.root / "started").exists)
        self.assertLess(time.monotonic() - start, 6)

    def test_cancelled_before_launch(self):
        with self.assertRaises(TimeoutError):
            discover(["unavailable"], self.root, self.env, lambda: True)
        with self.assertRaises(ValueError):
            discover([str(self.root / "no-cli")], self.root, self.env, lambda: False)


if __name__ == "__main__":
    unittest.main()
