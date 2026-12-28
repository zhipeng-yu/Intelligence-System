"""Native protocol tests. No production, account files or external providers."""
import base64
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch
import uuid

from automation.workbench_appserver import PROBE_AFTER, PROBE_GRACE, PROBE_ID, QUOTA, Rpc
from automation.workbench_execution import Cancelled, TaskError
from automation.workbench_native_session import command
from automation.workbench_tools import History
from automation.workbench_usage import Usage
from tests.workbench_native_fixture import fixture, code, answer, Fixture


def uid():
    return str(uuid.uuid4())


class Protocol(unittest.TestCase):
    def setUp(self):
        init = b'{"id":1,"result":{}}\n'
        self.host = Mock(stdin=io.BytesIO(), stdout=io.BytesIO(init))
        self.rpc = Rpc(self.host, lambda: False)
        self.tid, self.turn = uid(), uid()
        self.rpc.turn = self.tid, self.turn
        self.request = dict(method="item/tool/requestUserInput", id=19, params=dict(
            threadId=self.tid, turnId=self.turn, isBlocking=True,
            questions=[dict(id="size", question="选择尺寸", options=[dict(label="A4")])]))

    def response(self):
        return json.loads(self.host.stdin.getvalue().splitlines()[-1])

    def wait_for_relay(self):
        for _ in range(200):
            if self.rpc.failure or "result" in self.response():
                return
            time.sleep(.01)
        self.fail("teacher response did not finish")

    def test_unchanged_catalog_and_native_tools(self):
        args = str(command("codex", "logs"))
        for key in ("model_catalog_json", "multi_agent", "use_responses_lite", "baseInstructions",
                    "ephemeral", "isolatedDynamicTools", "dynamicTools", "outputSchema"):
            self.assertNotIn(key, args)
        self.assertIn('web_search="live"', args)

    def test_teacher_not_default_answers_a_blocking_question(self):
        self.rpc.poll_question = Mock(side_effect=[{"answers": None}, {"answers": ["A3"]}, {}])
        self.rpc.respond(self.request)
        self.wait_for_relay()
        self.assertEqual(self.response(), {"id": 19, "result": {"answers": {"size": {"answers": ["A3"]}}}})
        first, second, close = [call.args[0] for call in self.rpc.poll_question.call_args_list]
        self.assertEqual(first, second)
        self.assertEqual(first["questions"], [{"title": "选择尺寸", "options": ["A4"]}])
        self.assertEqual(close, dict(first, questions=[]))

    def test_healthy_quiet_turn_and_unresponsive_transport(self):
        self.host.poll.return_value = None
        sent = threading.Event()
        original = self.rpc.send

        def observe(message):
            original(message)
            sent.set()

        self.rpc.send = observe
        self.rpc.last_event -= PROBE_AFTER + 1
        self.assertTrue(self.rpc.healthy())
        self.assertTrue(sent.wait(2))
        self.assertEqual(self.response(), dict(method="environment/status", id=PROBE_ID,
                                               params=dict(environmentId="ledu")))
        self.rpc.last_event -= PROBE_GRACE
        self.assertFalse(self.rpc.healthy())
        self.host.stdout = io.BytesIO(json.dumps(dict(id=PROBE_ID, result=dict(status="ready"))).encode() + b"\n")
        self.assertEqual(self.rpc.read(), {})
        self.assertTrue(self.rpc.healthy())
        self.assertFalse(self.rpc.probing)
        self.host.poll.return_value = 1
        self.assertFalse(self.rpc.healthy())

    def test_same_question_survives_transient_failure_in_both_modes(self):
        sent = threading.Event()
        original = self.rpc.send

        def observe(message):
            original(message)
            sent.set()

        self.rpc.send = observe
        for blocking in (True, False):
            sent.clear()
            self.request["params"]["isBlocking"] = blocking
            self.rpc.poll_question = Mock(side_effect=[None, {"answers": ["A5"]}, {}])
            with patch.object(self.rpc.finished, "wait", return_value=False):
                self.rpc.respond(self.request)
                self.assertTrue(sent.wait(2))
            one, two, closed = self.rpc.poll_question.call_args_list
            self.assertEqual(one, two)
            self.assertEqual(closed.args[0], dict(one.args[0], questions=[]))
            self.assertEqual(self.response()["result"]["answers"]["size"]["answers"], ["A5"])

    def test_blocking_question_spans_an_hour_and_checks_quota_again_before_answer(self):
        self.rpc.usage = usage = Usage()
        usage.budget(200)
        usage.record(usage.begin(), 120)
        with patch("automation.workbench_appserver.time") as clock:
            clock.monotonic.return_value = 0

            def poll(fields):
                if not fields["questions"]:
                    return {}
                if clock.monotonic.return_value == 0:
                    clock.monotonic.return_value = 3600
                    return {"answers": None}
                usage.budget(0)
                return {"answers": ["A5"]}

            self.request["params"]["autoResolutionMs"] = 100
            self.rpc.poll_question = poll
            with patch.object(self.rpc.finished, "wait", return_value=False):
                self.rpc.respond(self.request)
                self.wait_for_relay()
        self.assertEqual(str(self.rpc.failure), QUOTA)
        self.assertNotIn("result", self.response())
        self.assertEqual(usage.snapshot()["tokens"], 120)

    def test_blocking_question_keeps_reader_free_for_probes_and_disconnects(self):
        opened, release = threading.Event(), threading.Event()

        def poll(data):
            opened.set()
            release.wait(3)
            return {"answers": None}

        self.rpc.poll_question = poll
        self.rpc.respond(self.request)
        try:
            self.assertTrue(opened.wait(2))
            self.host.poll.return_value = None
            self.rpc.last_event -= PROBE_AFTER + 1
            self.assertTrue(self.rpc.healthy())
            self.assertTrue(self.rpc.probing)
            self.host.stdout = io.BytesIO(
                b'{"method":"thread/environment/disconnected","params":{"environmentId":"ledu"}}\n')
            with self.assertRaises(ValueError):
                self.rpc.read()
        finally:
            self.rpc.finished.set()
            release.set()

    def test_unrecoverable_blocking_question_error_fails_instead_of_waiting_forever(self):
        self.rpc.poll_question = Mock(side_effect=OSError)
        self.rpc.respond(self.request)
        self.wait_for_relay()
        self.assertIsInstance(self.rpc.failure, TaskError)
        self.assertNotIn("result", self.response())

    def test_optional_question_does_not_stall_receipts(self):
        opened, release = threading.Event(), threading.Event()

        def poll(data):
            opened.set()
            release.wait(3)
            return {"answers": ["A5"]}

        self.rpc.poll_question = poll
        self.request["params"]["isBlocking"] = False
        self.rpc.respond(self.request)
        self.assertTrue(opened.wait(2))
        self.assertNotIn("result", self.response())
        release.set()
        self.wait_for_relay()
        self.assertEqual(self.response()["result"]["answers"]["size"]["answers"], ["A5"])

    def test_mixed_question_never_forwards_secret_fields_or_discards_the_public_part(self):
        self.rpc.poll_question = Mock(return_value={"answers":["A4"]})
        self.request["params"]["questions"].append(dict(id="private", isSecret=True, question="Private"))
        self.rpc.respond(self.request)
        self.wait_for_relay()
        self.assertEqual(self.response()["result"]["answers"], {"size":{"answers":["A4"]}})
        self.assertNotIn("Private", str(self.rpc.poll_question.call_args_list))

    def test_only_correlated_public_mcp_forms_are_relayed(self):
        self.rpc.poll_question = Mock(return_value={"answers": ["A4", "是", "3", "跳过此项"]})
        fields = {"paper": {"type": "string", "enum": ["A4", "A3"]},
                  "print": {"type": "boolean"}, "copies": {"type": "integer"}, "note": {"type": "string"}}
        schema = dict(type="object", properties=fields, required=["paper", "print", "copies"])
        params = dict(mode="form", message="选择纸张", requestedSchema=schema, threadId=self.tid, turnId=self.turn)
        event = dict(method="mcpServer/elicitation/request", id=44, params=params)
        for change in (dict(mode="url"), dict(threadId=uid()), dict(turnId=None), dict(message="登录验证码"),
                       dict(requestedSchema=dict(schema, properties={"api_key":{"type":"string"}}))):
            self.rpc.respond(dict(event, params=dict(params, **change)))
            self.assertEqual(self.response()["result"], {"action":"cancel"})
        self.rpc.poll_question.assert_not_called()
        self.host.stdin.seek(0)
        self.host.stdin.truncate()
        self.rpc.send({"method":"test"})
        self.rpc.respond(event)
        self.wait_for_relay()
        self.assertEqual(self.response()["result"], {"action":"accept", "content":{"paper":"A4","print":True,"copies":3}})
        self.assertTrue(self.rpc.poll_question.call_args_list[0].args[0]["questions"][0]["form"])

    def test_public_examples_survive_home_path_projection(self):
        from automation.workbench_appserver import public_text
        example = "示例 C:\\Users\\Sample\\Demo.txt"
        result = public_text(example + "\n" + str(Path.home() / "real.txt"), Path("work"))
        self.assertEqual(result, example + "\n~/real.txt")

    def test_no_secret_foreign_or_host_request_forwarded(self):
        self.rpc.poll_question = Mock()
        params = self.request["params"]
        for mismatch in ({"turnId": uid()}, {"threadId": uid()},
                         {"questions": [dict(params["questions"][0], isSecret=True)]}):
            self.rpc.respond(dict(self.request, params=dict(params, **mismatch)))
            self.assertEqual(self.response()["result"], {"answers": {}})
        for name, expected in [("permissions", {"permissions": {}, "scope": "turn"}),
                               ("commandExecution", {"decision": "decline"}), ("fileChange", {"decision": "decline"})]:
            self.rpc.respond(dict(self.request, method=f"item/{name}/requestApproval"))
            self.assertEqual(self.response()["result"], expected)
        self.rpc.respond(dict(self.request, method="account/chatgptAuthTokens/refresh"))
        self.assertIn("error", self.response())
        self.rpc.poll_question.assert_not_called()

    def simulate(self, events, usage=None, baseline=0, images=None, agents=None, progress=None):
        usage = usage or Usage()
        def event(method, **data):
            return dict(method=method, params={"threadId": self.tid, "turnId": self.turn, **data})
        data = [event(name, **payload) for name, payload in events]
        data.append(event("turn/completed", turn=dict(id=self.turn, status="completed")))
        self.rpc.read = Mock(side_effect=data)
        self.rpc.call = Mock(side_effect=[dict(turn=dict(id=self.turn)), *(images or [])])
        return self.rpc.run(self.tid, dict(cwd="work"), [], "gpt-6.2-sol", "medium", baseline,
                            usage, progress, None, agents or {}, lambda: None)

    def test_public_text_deltas_replace_in_place_and_do_not_mix_with_final_reply(self):
        from automation.workbench_activity import Activity
        progress = Mock()
        progress.activity = Activity(None, Mock(progress=None))
        first = dict(id="a", type="agentMessage", phase="commentary")
        command = dict(id="c", type="commandExecution", command="python run.py")
        last = dict(id="b", type="agentMessage", phase="final_answer")
        result = self.simulate([
            ("item/started", dict(item=first)),
            ("item/agentMessage/delta", dict(itemId="a", delta="先")),
            ("item/agentMessage/delta", dict(itemId="a", delta="算")),
            ("item/completed", dict(item=dict(first, text="先算一下。"))),
            ("item/started", dict(item=command)),
            ("item/commandExecution/outputDelta", dict(itemId="c", delta="输出\n")),
            ("item/completed", dict(item=dict(command, exitCode=0))),
            ("item/started", dict(item=last)),
            ("item/agentMessage/delta", dict(itemId="b", delta="完成")),
            ("item/completed", dict(item=dict(last, text="完成。"))),
            ("thread/tokenUsage/updated", dict(tokenUsage=dict(total=dict(totalTokens=100))))
        ], progress=progress)
        self.assertEqual(result[0], "完成。")
        note, tool = json.loads(progress.activity.snapshot(final=True))["steps"]
        self.assertEqual(note["title"], "先算一下。")
        self.assertEqual(tool["output"], "输出\n")
        progress.assert_called_with("完成", "正在回答")

    def test_child_plan_and_command_do_not_replace_parent_plan_or_streaming_answer(self):
        from automation.workbench_activity import Activity
        child, turn = uid(), uid()
        tag = dict(threadId=child, turnId=turn)
        info = dict(thread=dict(id=child, parentThreadId=self.tid, sessionId=self.tid, environments=[dict(cwd="work")]))
        progress = Mock()
        progress.activity = Activity(None, Mock(progress=None))
        msg = dict(id="answer", type="agentMessage", phase="final_answer")
        cmd = dict(id="step", type="commandExecution", command="python -c private")
        self.simulate([
            ("turn/plan/updated", dict(plan=[dict(step="合并", status="inProgress")])),
            ("turn/started", dict(threadId=child, turn=dict(id=turn))),
            ("turn/plan/updated", dict(tag, plan=[dict(step="核对", status="pending")])),
            ("item/started", dict(item=msg)),
            ("item/agentMessage/delta", dict(itemId="answer", delta="正文")),
            ("item/started", dict(tag, item=cmd)),
            ("item/completed", dict(tag, item=dict(cmd, status="completed", exitCode=0))),
            ("turn/plan/updated", dict(tag, plan=[dict(step="核对", status="completed")])),
            ("thread/tokenUsage/updated", dict(tag, tokenUsage=dict(total=dict(totalTokens=50)))),
            ("turn/completed", dict(threadId=child, turn=dict(id=turn, status="completed"))),
            ("item/completed", dict(item=dict(msg, text="正文"))),
            ("thread/tokenUsage/updated", dict(tokenUsage=dict(total=dict(totalTokens=100))))
        ], agents={child:0}, images=[info], progress=progress)
        progress.assert_called_once_with("正文", "正在回答")
        view = json.loads(progress.activity.snapshot(final=True))
        self.assertEqual(view["plan"], [dict(agent=0, title="合并", state="unreported"),
                                         dict(agent=1, title="核对", state="completed")])
        self.assertEqual(view["agents"], [dict(agent=1, title="并行子任务 · 50 Token", state="completed")])
        self.assertEqual(view["steps"][0], dict(agent=1, title="执行命令 · Python · 退出码 0", state="completed"))
        self.assertEqual(view["steps"][1]["rows"], [dict(agent=1,title="核对",state="pending")])

    def test_cumulative_cost_missing_moderated_and_quota(self):
        tokens = ("thread/tokenUsage/updated", dict(tokenUsage=dict(total=dict(totalTokens=155))))
        usage = Usage()
        self.assertEqual(self.simulate([tokens, tokens], usage, 120)[2], 155)
        self.assertEqual(usage.snapshot()["tokens"], 35)
        with self.assertRaises(TaskError):
            self.simulate([("thread/tokenUsage/updated", dict(tokens[1], threadId=uid()))])
        usage = Usage()
        usage.budget(155)
        with self.assertRaises(TaskError):
            self.simulate([tokens], usage)
        self.assertEqual(usage.snapshot()["tokens"], 155)
        with self.assertRaises(ValueError):
            self.simulate([tokens, ("item/completed", dict(item=dict(type="agentMessage", id="a",
                moderation={"display": {"mode": "hide"}}, text="hidden")))])

    def test_parallel_children_apply_their_own_model_to_resumed_deltas(self):
        first, second, turn = uid(), uid(), uid()
        def started(child):
            return ("turn/started", dict(threadId=child, turn=dict(id=turn)))
        def tokens(child, count):
            return ("thread/tokenUsage/updated", dict(threadId=child, turnId=turn,
                                                     tokenUsage=dict(total=dict(totalTokens=count))))
        def done(child):
            return ("turn/completed", dict(threadId=child, turn=dict(id=turn, status="completed")))
        usage = Usage("gpt-6.2-sol", {"gpt-6.2-sol": 100, "gpt-6.3-astra": 400, "gpt-6-luna": 5})
        agents = {first: 80, second: 90}
        def info(child, model):
            return dict(thread=dict(id=child, parentThreadId=self.tid, sessionId=self.tid,
                                    environments=[dict(cwd="work")], model=model))
        self.simulate([started(first), started(second), tokens(first, 82), tokens(second, 93),
                       tokens(first, 82), done(second), done(first),
                       ("thread/tokenUsage/updated", dict(tokenUsage=dict(total=dict(totalTokens=107))))],
                      usage, 100, [info(first, "gpt-6.3-astra"), info(second, "gpt-6-luna")], agents)
        self.assertEqual(agents, {first: 82, second: 93})
        self.assertEqual(usage.snapshot(), dict(tokens=12, complete=True, images=0,
                                                other_models={"gpt-6.3-astra": 2, "gpt-6-luna": 3}))
        usage.budget(1516)
        self.assertFalse(usage.exhausted())
        usage.budget(1515)
        self.assertFalse(self.rpc.healthy())
        self.assertEqual(str(self.rpc.failure), QUOTA)

    def test_unfinished_child_preserves_usage_and_public_warning(self):
        from automation.workbench_activity import Activity
        progress = Mock()
        progress.activity = Activity(None, Mock(progress=None))
        child, turn = uid(), uid()
        info = dict(thread=dict(id=child, parentThreadId=self.tid, sessionId=self.tid,
                                environments=[dict(cwd="work")], model="gpt-6.2-sol"))
        usage = Usage()
        self.simulate([("turn/started", dict(threadId=child, turn=dict(id=turn))),
                       ("thread/tokenUsage/updated", dict(threadId=child, turnId=turn,
                            tokenUsage=dict(total=dict(totalTokens=8)))),
                       ("thread/tokenUsage/updated", dict(tokenUsage=dict(total=dict(totalTokens=17))))],
                      usage, 0, [info], {child:0}, progress)
        self.assertEqual(usage.snapshot()["tokens"], 25)
        self.assertFalse(usage.snapshot()["complete"])
        self.assertIn("子任务未回报完成", progress.activity.snapshot(final=True))

    def test_failed_or_corrupt_sibling_does_not_cancel_another_image(self):
        b64 = base64.b64encode(png()).decode("ascii")
        image = dict(type="imageGeneration", status="completed", id="a", result=b64)
        events = [("thread/tokenUsage/updated", dict(tokenUsage=dict(total=dict(totalTokens=155)))),
                  ("item/completed", dict(item=image)),
                  ("item/completed", dict(item=dict(image, id="b", status="failed"))),
                  ("item/completed", dict(item=dict(image, id="c", result="bad")))]
        self.assertEqual(self.simulate(events)[1], [(None, png())])
        self.assertEqual(self.rpc.delivery_issues, ["image"])

    def test_stream_urls_markdown_long_text_and_structured_question(self):
        from automation.workbench_activity import Activity
        progress = Mock()
        progress.activity = Activity(None, Mock(progress=None))
        parts = ["    前文。http", "s://example.org/lesson 后文", "[链接](https://example.org/1)", "文"*60001+"🙂\n"]
        msg = dict(id="msg", type="agentMessage", phase="final_answer")
        result = self.simulate([
            ("item/started",dict(item=msg)),
            *(("item/agentMessage/delta",dict(itemId="msg",delta=p)) for p in parts),
            ("item/completed",dict(item=dict(msg,text="".join(parts),questions=[dict(title="时间？",options=["上午","下午"])]))),
            ("thread/tokenUsage/updated",dict(tokenUsage=dict(total=dict(totalTokens=33))))],progress=progress)
        self.assertEqual([entry.args[0] for entry in progress.call_args_list],
                         ["".join(parts[:i+1]) for i in range(len(parts))])
        self.assertEqual(result[0], "".join(parts))
        q = json.loads(progress.activity.snapshot())["steps"][0]
        self.assertEqual((q["kind"],q["title"],q["options"]), ("question","时间？",["上午","下午"]))

    def test_stdio_reads_whole_frames_without_lifetime_byte_budget(self):
        self.host.stdout = io.BytesIO(b'{"method":"one"}\n{"method":"two"}\n{"unfinished":')
        self.rpc.remaining = 2
        self.assertEqual(self.rpc.read()["method"],"one")
        self.assertEqual(self.rpc.read()["method"],"two")
        with self.assertRaises(ValueError):
            self.rpc.read()

    def test_image_indirection_and_failed_revision(self):
        image = dict(type="imageGeneration", status="completed", id="a", fileId="file_1")
        tokens = ("thread/tokenUsage/updated", dict(tokenUsage=dict(total=dict(totalTokens=155))))
        events = [tokens, ("item/completed", dict(item=image))]
        data = base64.b64encode(png()).decode("ascii")
        _, outputs, _ = self.simulate(events, images=[dict(url="data:image/png;base64," + data)])
        self.assertEqual(outputs, [(None, png())])
        usage = Usage()
        events.append(("item/completed", dict(item=dict(image, status="failed"))))
        self.assertEqual(self.simulate(events, usage)[1], [])
        self.assertEqual(usage.snapshot()["images"], 1)


def png():
    from PIL import Image
    with io.BytesIO() as s:
        Image.new("RGB", (7, 5), "red").save(s, "PNG")
        return s.getvalue()


class Chat:
    """One synthetic chat, using real bindings and an authoritative history."""
    def __init__(self, executor):
        self.executor = executor
        self.home, self.scope = executor.home, uuid.uuid4().hex * 2
        self.root = self.home.parents[1]
        self.thread = uid()
        self.rows, self.files, self.stream = [], {}, []
        self.restart()

    def restart(self):
        self.executor.catalog = [dict(id="gpt-6.2-sol", efforts=["medium"])]
        if not self.executor.ready(self.root):
            raise RuntimeError

    def binding(self):
        return json.loads((self.executor.states / (self.scope + ".json")).read_bytes())

    def submit(self, text, *, model="gpt-6.2-sol", cancelled=lambda: False, **kwargs):
        job_id = uid()
        self.rows.append(dict(id=job_id + "-user", role="user", content=text, files=[]))
        latest = self.rows[-24:]
        job = dict(thread_id=self.thread, id=job_id, native_scope=self.scope, native_files=len(self.files),
                   messages=latest)
        self.usage = Usage()
        history = History(latest, "older" if len(self.rows) > 24 else None,
                          lambda _: dict(messages=self.rows[:-24], next_cursor=None),
                          lambda f, stream: stream.write(self.files[f["id"]]))
        with tempfile.TemporaryDirectory(dir=self.root) as folder:
            task = Path(folder)
            (task / "out").mkdir()
            result = self.executor.execute(
                task, [dict(m, files=[]) for m in latest], cancelled,
                model=model, effort="medium", history=history, usage=self.usage,
                progress=kwargs.pop("progress", lambda text, stage: self.stream.append(text)),
                job=job, verify=lambda: None, check=lambda entry, **flags: dict(keep=[entry["job_id"]]), **kwargs)
            files = []
            for name in result["files"]:
                key = uid()
                self.files[key] = (task / "out" / name).read_bytes()
                files.append(dict(id=key, name=name, size=len(self.files[key]), mime="image/png"))
            self.rows.append(dict(id=job_id + "-assistant", role="assistant", content=result["content"], files=files))
        return result


@unittest.skipUnless(os.name == "nt", "requires Windows Codex and its primary runtime")
class SignedServers(unittest.TestCase):
    def test_lease_cancellation_while_waiting_prevents_followup(self):
        from tests.workbench_native_fixture import question
        calls, lost = [], threading.Event()

        def provider(req):
            calls.append(1)
            return question(req)

        def poll(fields):
            lost.set()
            return {"answers": ["周二"]}

        with fixture(provider) as executor:
            chat = Chat(executor)
            with self.assertRaises(Cancelled):
                chat.submit("test", cancelled=lost.is_set, poll_question=poll)
            self.assertTrue(lost.is_set())
            self.assertEqual(calls, [1])
            self.assertEqual(chat.binding()["total"], 0)

    def test_question_aborts_on_budget_change_without_another_provider_request(self):
        from tests.workbench_native_fixture import question
        calls = []

        def provider(req):
            calls.append(1)
            return question(req)

        with fixture(provider) as executor:
            chat = Chat(executor)

            def poll(fields):
                chat.usage.budget(0)
                return {"answers": ["周二"]}

            with self.assertRaisesRegex(TaskError, QUOTA):
                chat.submit("test", poll_question=poll)
            self.assertEqual(calls, [1])

    def test_resume_changes_model_and_counts_only_new_tokens(self):
        seen = []
        def respond(req):
            seen.append(req["model"])
            return answer("fixed")

        with fixture(respond, local=True) as executor:
            chat = Chat(executor)
            executor.catalog.append(dict(id="gpt-6.3-astra", efforts=["medium"]))
            for i, model in enumerate(["gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.2-sol"], 1):
                chat.submit("test", model=model)
                self.assertEqual(chat.usage.snapshot()["tokens"], 150)
                self.assertEqual(chat.binding()["total"], 150 * i)
            self.assertEqual(seen, ["gpt-6.2-sol", "gpt-6.3-astra", "gpt-6.2-sol"])

    def test_parent_child_isolation_and_metering(self):
        seen = []
        child_done = threading.Event()
        def reply(req):
            seen.append(req["model"])
            last = req["input"][-1]
            if len(seen) == 1:
                return dict(type="function_call", id="fc_1", call_id="call_1", namespace="collaboration",
                            name="spawn_agent", arguments=json.dumps(dict(task_name="unit", message="return OK")))
            if len(seen) == 5:
                return dict(type="function_call", id="fc_2", call_id="call_2", namespace="collaboration",
                            name="followup_task", arguments=json.dumps(dict(target="unit", message="return OK again")))
            if last["type"] == "agent_message":
                return code('text(await tools.exec_command({cmd:"python -c \\"print(6*7)\\""}))')
            if last["type"] == "custom_tool_call_output":
                if "42" in str(last["output"]):
                    child_done.set()
                return answer("child-private")
            child_done.wait(6)
            time.sleep(.4)
            return answer("parent-public")

        with fixture(reply, local=True) as e:
            chat = Chat(e)
            from automation.workbench_activity import Activity
            progress = Mock(side_effect=lambda text, stage: chat.stream.append(text))
            progress.activity = Activity(None, Mock(progress=None))
            self.assertEqual(chat.submit("Use a subagent", progress=progress)["content"], "parent-public")
            view = json.loads(progress.activity.snapshot())
            self.assertEqual(view["agents"], [{"agent":1, "title":"并行子任务 · 300 Token", "state":"completed"}])
            self.assertNotIn("child-private", str(view))
            self.assertTrue(any(step["agent"] == 1 and "Python" in step["title"] for step in view["steps"]))
            self.assertTrue(child_done.is_set())
            self.assertEqual(seen, ["gpt-6.2-sol"]*4)
            self.assertNotIn("child-private", str(chat.stream))
            self.assertIn("parent-public", chat.stream)
            self.assertEqual(chat.usage.snapshot(), dict(tokens=600, images=0, complete=True))
            state = chat.binding()
            self.assertEqual(state["total"], 300)
            self.assertEqual(list(state["agents"].values()), [300])
            child_done.clear()
            self.assertEqual(chat.submit("Follow up")["content"], "parent-public")
            self.assertTrue(child_done.is_set())
            self.assertEqual(chat.usage.snapshot(), dict(tokens=600, images=0, complete=True))
            state = chat.binding()
            self.assertEqual(state["total"], 600)
            self.assertEqual(list(state["agents"].values()), [600])
            e.forget(chat.root, state, lambda: False)
            self.assertFalse((e.workspaces / chat.scope).exists())

    def test_real_user_input_tool_preserves_option_descriptions_and_free_text(self):
        sent = []
        def respond(req):
            last = req["input"][-1]
            if last["type"] == "custom_tool_call_output":
                return answer("confirmed" if "Wednesday" in str(last["output"]) else "missing")
            return code('text(await tools.message_user__request_user_input({questions:[{id:"date",'
                        'header:"Date",question:"Which date?",options:[{label:"Monday",description:"First day"},'
                        '{label:"Tuesday",description:"Second day"}]}]}))')

        def poll(data):
            sent.append(data)
            return {"answers": ["Wednesday"]}

        with fixture(respond) as e:
            self.assertEqual(Chat(e).submit("test", poll_question=poll)["content"], "confirmed")
            self.assertEqual(sent[0]["questions"][0]["options"],
                             [dict(label="Monday", description="First day"),
                              dict(label="Tuesday", description="Second day")])
            self.assertEqual(sent[1]["questions"], [])

    def test_generated_images_do_not_choose_the_binding_or_prune_path(self):
        with fixture(lambda _: answer("synthetic image receipt")) as e:
            chat = Chat(e)
            outside = chat.root / "sentinel.png"
            outside.write_bytes(b"unchanged")
            receipts = [(str(outside), png()), (None, png())]
            run = Rpc.run
            def with_images(*args):
                _, _, total = run(*args)
                if total == 150:
                    return "Images", receipts, total
                return "[v1](images/生成图片-1.png)", [(None, png())], total
            with patch.object(Rpc, "run", with_images):
                self.assertEqual(len(chat.submit("Generate")["files"]), 2)
                original = chat.binding()
                self.assertEqual(chat.submit("Revise")["files"], ["生成图片-1.png"])
            saved = e.workspaces / chat.scope
            self.assertEqual([p.name for p in saved.iterdir()], [chat.binding()["job_id"]])
            self.assertNotEqual(original["job_id"], chat.binding()["job_id"])
            self.assertEqual(len(list(saved.rglob("*.png"))), 3)
            self.assertEqual(outside.read_bytes(), b"unchanged")

    def test_fourteen_turns_restart_and_missing_rollout(self):
        requests = []
        def reply(req):
            requests.append("first-canary" in str(req["input"]))
            return answer(f"Reply {len(requests)}")
        with fixture(reply) as e:
            chat = Chat(e)
            chat.submit("first-canary")
            original = chat.binding()
            for i in range(2, 15):
                if i == 14:
                    chat.executor = Fixture()
                    chat.executor.port, chat.executor.home = e.port, e.home
                    chat.restart()
                self.assertEqual(chat.submit(str(i))["content"], f"Reply {i}")
                self.assertEqual(chat.usage.snapshot()["tokens"], 150)
                self.assertEqual(chat.binding()["codex"], original["codex"])
            self.assertEqual(requests, [True]*14)
            self.assertEqual(chat.binding()["total"], 2100)
            chat.executor.rpc(chat.root, lambda: False, lambda rpc: rpc.call(
                "thread/delete", threadId=original["codex"]))
            self.assertEqual(chat.submit("cold")["content"], "Reply 15")
            self.assertNotEqual(chat.binding()["codex"], original["codex"])
            self.assertFalse(requests[-1])
