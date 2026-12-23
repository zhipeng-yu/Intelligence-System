"""Scripted app-server protocol only. No account, network, or real credentials."""
import io
import json
import os
from pathlib import Path
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from automation import workbench_desktop as desktop
from automation import workbench_worker as worker


def response(n, **result):
    return {"id": n, "result": result}


def item(kind, **values):
    return {"method": "item/completed", "params": {
        "threadId": "thread", "turnId": "turn", "item": {"type": kind, **values}}}


def completed(status="completed", info=None):
    return {"method": "turn/completed", "params": {
        "threadId": "thread", "turn": {"id": "turn", "status": status,
                                       "error": {"codexErrorInfo": info}}}}


class DesktopProtocol(unittest.TestCase):
    def setUp(self):
        self.ready = dict(thread=dict(id="thread", ephemeral=True, path=None, turns=[], environments=[]),
                          approvalPolicy="never", sandbox={"type": "readOnly"}, isolatedDynamicTools=True,
                          model="fake", modelProvider="openai", reasoningEffort="high", instructionSources=[])
        self.payload = dict(messages=[{"role": "user", "content": "synthetic-private"}],
                            images=["data:image/jpeg;base64,QQ=="])
        self.answer = {"content": "结果", "files": []}
        self.final = item("agentMessage", phase="final_answer", text=self.answer["content"])
        self.started = response(4, turn={"id": "turn"})
        self.auth = response(2, account={"type": "chatgpt"})

    def invoke(self, *events, check=False, cancelled=lambda: False):
        data = b"".join(json.dumps(x).encode() + b"\n" for x in events)
        child = SimpleNamespace(stdin=io.BytesIO(), stdout=io.BytesIO(data))
        try:
            return desktop.conversation(child, Path.cwd(), "fake", "high", "instructions",
                                        None if check else self.payload, cancelled)
        finally:
            self.sent = [json.loads(line) for line in child.stdin.getvalue().splitlines()]

    def call(self, *events):
        return self.invoke(response(1), self.auth, response(3, **self.ready), *events)

    def test_binding_and_early_events(self):
        reply = self.call(item("userMessage"), self.final, self.started, completed())
        self.assertEqual(reply["reply"], self.answer)
        start, turn = (msg["params"] for msg in self.sent[-2:])
        self.assertTrue(start["ephemeral"] and start["isolatedDynamicTools"])
        self.assertEqual(start["dynamicTools"], [])
        self.assertNotIn("outputSchema", turn)
        self.assertFalse(start["allowProviderModelFallback"])
        self.assertEqual(start["config"]["model_reasoning_effort"], "high")
        self.assertEqual((start["model"], turn["model"], turn["effort"]), ("fake", "fake", "high"))
        self.assertEqual((start["environments"], turn["environments"]), ([], []))
        self.assertEqual(turn["input"][1], dict(type="image", url=self.payload["images"][0]))
        self.assertEqual(json.loads(turn["input"][0]["text"]), self.payload["messages"])
        self.assertNotIn("synthetic-private", json.dumps(self.sent[:-1]))

    def test_rejects_unsafe_thread_before_material(self):
        for key, value in (("isolatedDynamicTools", False), ("instructionSources", ["other"]),
                           ("sandbox", {"type": "workspaceWrite"}), ("approvalPolicy", "on-request"),
                           ("modelProvider", "other"), ("model", "other"), ("reasoningEffort", "low"),
                           ("ephemeral", False), ("path", "existing"), ("turns", [1]), ("environments", ["local"])):
            with self.subTest(key=key):
                state = {**self.ready, "thread": self.ready["thread"].copy()}
                (state if key in state else state["thread"])[key] = value
                try:
                    result = self.invoke(response(1), self.auth, response(3, **state))
                except ValueError:
                    pass
                else:
                    self.assertTrue(result["offline"])
                self.assertEqual(self.sent[-1]["method"], "thread/start")
                self.assertNotIn("synthetic-private", json.dumps(self.sent))

    def test_offline_checks_do_not_infer(self):
        self.assertTrue(self.invoke(response(1), response(2, account=None))["offline"])
        for value in ({"rateLimitReachedType": "weekly"}, {"spendControlReached": True}):
            self.assertTrue(self.invoke(response(1), self.auth, response(5, rateLimits=value), check=True)["offline"])
        result = self.invoke(response(1), self.auth, response(5, rateLimits={}),
                             response(3, **self.ready), check=True)
        self.assertTrue(result["ready"])
        self.assertNotIn("turn/start", [msg["method"] for msg in self.sent])

    def test_no_fallback_partial_reply_or_tool_calls(self):
        for events in ([{"method": "model/rerouted"}, self.started, self.final, completed()],
                       [self.started, {"id": 6, "method": "item/tool/call"}],
                       [self.started, item("commandExecution"), self.final, completed()],
                       [self.started, self.final, completed("failed")], [self.started, self.final],
                       [self.started, self.final, self.final, completed()],
                       [self.started, completed()],
                       [self.started, {"method": "turn/completed", "params": {"threadId": "other"}}]):
            with self.assertRaises(ValueError):
                self.call(*events)
        self.payload["images"] = ["https://example.invalid/"]
        with self.assertRaises(ValueError):
            self.call(self.started, self.final, completed())
        self.assertNotIn("synthetic-private", json.dumps(self.sent))

    def test_auth_and_capacity_errors(self):
        for reason in ("unauthorized", "usageLimitExceeded", {"httpConnectionFailed": {"httpStatusCode": 401}}):
            self.assertTrue(self.call(self.started, completed("failed", reason))["offline"])
        self.assertTrue(self.call(self.started, completed("failed", "contextWindowExceeded"))["capacity"])

    def test_environment_and_site_are_fixed(self):
        with patch.dict(os.environ, {"SystemRoot": "Windows", "OPENAI_API_KEY": "private",
                                     "WORKBENCH_WORKER_KEY": "private", "CODEX_SESSION_ID": "private"}):
            for proxy in ("http://example.invalid", "http://name@127.0.0.1:80", "http://127.0.0.1:80"):
                with patch.object(desktop.urllib.request, "getproxies_registry", return_value={"https": proxy},
                                  create=True):
                    env = desktop.cli_environment(Path.cwd())
                self.assertEqual(env.get("HTTPS_PROXY"), proxy if proxy == "http://127.0.0.1:80" else None)
                self.assertNotIn("private", env.values())
        with patch.object(desktop, "desktop_key") as key, patch("sys.argv", [
                "worker", "--desktop", "--base-url", desktop.ORIGIN + ".invalid"]):
            self.assertEqual(worker.main(), 2)
            key.assert_not_called()


if __name__ == "__main__":
    unittest.main()
