"""Isolated scripted turns. No real account, network or profile reads."""
import io
import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from automation import workbench_desktop as desktop
from automation import workbench_warm as warm
from tests.test_workbench_desktop import response, completed, item


class PublicProgress(unittest.TestCase):
    def setUp(self):
        self.auth = {"type": "chatgpt", "email": "synthetic"}
        self.events = [response(1), response(2, account=self.auth),
                       response(3, thread=dict(id="thread", ephemeral=True, path=None, turns=[], environments=[]),
                                approvalPolicy="never", sandbox={"type": "readOnly"}, isolatedDynamicTools=True,
                                model="fake", modelProvider="openai", reasoningEffort="ultra", instructionSources=[])]
        self.data = {"messages": [{"role": "user", "content": "sample-user", "files": [], "omitted_files": 0}],
                     "images": []}
        self.tools = SimpleNamespace(specs=[], names={"python"}, dispatch=Mock(return_value={}),
                                     result=lambda text: {"content": text, "files": []})
        self.output = []
        self.begin = response(4, turn={"id": "turn"})
        self.end = [item("agentMessage", id="public", phase="final_answer", text="正式结果"), completed()]
        self.tool = {"method": "item/tool/call", "id": 98, "params": dict(
            threadId="thread", turnId="turn", tool="python", callId="one", arguments={"code": "private"})}

    def run_events(self, *events, prewarm=False):
        fp = io.BytesIO()
        child = SimpleNamespace(stdin=fp, stdout=io.BytesIO(
            b"".join(json.dumps(e).encode()+b"\n" for e in self.events + list(events))))
        notify = lambda t, s: self.output.append((t, s))
        slot = SimpleNamespace(bind=lambda c, s: (self.data, self.tools, notify))
        result = desktop.conversation(child, Path.cwd(), "fake", "ultra", "instructions",
                                      None if prewarm else self.data, lambda: False, self.tools, notify,
                                      slot if prewarm else None)
        self.sent = [json.loads(row) for row in fp.getvalue().splitlines()]
        return result

    def test_forward_only_matching_final_answer_including_early_deltas(self):
        def start(phase):
            return {**item("agentMessage", phase=phase, id="public"), "method": "item/started"}
        def delta(text="private", **kwargs):
            return {"method": "item/agentMessage/delta", "params": {
                "threadId": "thread", "turnId": "turn", "itemId": "public", "delta": text, **kwargs}}
        answer = self.run_events(delta(), start(None), delta(), start("commentary"), delta(),
                                 self.tool, start("final_answer"), delta("正"), self.begin,
                                 delta(threadId="other"), delta(turnId="other"), delta(itemId="unknown"),
                                 delta("式"), self.end[0], delta(), self.end[1])
        self.assertEqual(self.output, [("", "正在计算"), ("", "正在处理"), ("正", "正在回答"), ("正式", "正在回答")])
        self.assertEqual(answer["reply"]["content"], "正式结果")
        self.assertEqual(self.sent[4]["params"]["input"][0]["text"], "sample-user")

    def test_changed_login_never_receives_teacher_input(self):
        for account in (None, {"type": "chatgpt", "email": "other"}):
            self.assertTrue(self.run_events(response(6, account=account), prewarm=True)["offline"])
            self.assertNotIn("sample-user", str(self.sent))
        signed_out = {"method": "account/updated", "params": {"authMode": None}}
        self.assertTrue(self.run_events(signed_out, response(6, account=self.auth), prewarm=True)["offline"])
        self.assertNotIn("sample-user", str(self.sent))
        self.run_events(response(6, account=self.auth), self.begin, *self.end, prewarm=True)
        self.assertEqual(sum(e["method"] == "turn/start" for e in self.sent), 1)

    def test_tool_offline_is_reported_without_new_turn(self):
        self.tools.dispatch.side_effect = desktop.ExecutorOffline
        self.assertTrue(self.run_events(self.begin, self.tool)["offline"])

    def test_history_is_structured_and_has_no_transport_metadata(self):
        self.tools.history = SimpleNamespace(cursor="private-cursor")
        current = self.data["messages"][0]
        text = desktop.task_text([dict(current,id="private-id",omitted_files=2),current],self.tools)
        self.assertNotIn("private", text)
        data = json.loads(text)
        self.assertTrue(data["earlier_history"])
        self.assertEqual(data["history"][0]["omitted_files"], 2)
        self.assertEqual(data["current"], {"role":"user","content":"sample-user"})


class SingleUse(unittest.TestCase):
    def test_fresh_slots_and_failures_never_replayed(self):
        seen = []
        def invoke(cwd, model, effort, payload, cancelled, tools, warm):
            self.assertIsNone(payload)
            data, bound, _ = warm.bind(SimpleNamespace(poll=lambda: None), tools.specs)
            seen.append((cwd, data, bound))
            if data == "failed":
                raise ValueError
            return {"reply": data}
        app = SimpleNamespace(invoke=invoke, catalog=[dict(id="fake", is_default=True, default_effort="ultra",
                                                           efforts=["ultra", "medium"])])
        with tempfile.TemporaryDirectory() as root, patch.object(warm,"Tools",return_value=SimpleNamespace(specs=[])):
            pool = warm.WarmPool(app, Path(root), threading.Event())
            try:
                with pool.changed:
                    self.assertTrue(pool.changed.wait_for(lambda: len(pool.ready)==2, 4))
                def submit(data, effort="ultra", specs=()):
                    return pool.submit("fake", effort, data, SimpleNamespace(specs=list(specs)), None, lambda:False)
                self.assertIsNone(submit("wrong", "medium"))
                self.assertIsNone(submit("wrong", specs=["different"]))
                self.assertEqual(submit("first"), {"reply": "first"})
                with self.assertRaises(ValueError):
                    submit("failed")
                self.assertEqual([data for _, data, _ in seen], ["first","failed"])
                self.assertNotEqual(seen[0][0], seen[1][0])
                self.assertIsNot(seen[0][2], seen[1][2])
            finally:
                pool.close()
            self.assertEqual(list(Path(root).iterdir()), [])
