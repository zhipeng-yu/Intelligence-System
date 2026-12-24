"""Account-mode safety using temporary homes, mocks and a loopback provider."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

from automation.workbench_appserver import Rpc
from automation.workbench_current_login import CurrentLogin
from automation.workbench_execution import TaskError
from automation import workbench_worker as worker
from tests.test_workbench_appserver import Chat
from tests.workbench_native_fixture import HostFixture, answer, code, fixture


class CurrentAccountTests(unittest.TestCase):
    def test_inherit_local_runtime_and_official_catalog_without_parent_identity(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with patch("automation.workbench_native_session.installed_cli", return_value=Path(sys.executable)):
                executor = HostFixture()
            executor.home = root / "index"
            executor.port = 1
            with patch.dict(os.environ, WORKBENCH_WORKER_KEY="synthetic", CODEX_THREAD_ID="parent",
                            OPENAI_API_KEY="synthetic", PATH="normal-path"):
                args, env = CurrentLogin.launch(executor, root)
            self.assertEqual(env["PATH"], "normal-path")
            self.assertEqual(env["CODEX_HOME"], str(executor.server_home))
            self.assertFalse({"WORKBENCH_WORKER_KEY", "CODEX_THREAD_ID", "OPENAI_API_KEY"} & env.keys())
            self.assertIn("--forced-login-method", args)
            for override in ("instructions=", "mcp_servers", "skills.", "plugins", "browser_use", "computer_use"):
                self.assertNotIn(override, " ".join(args))
            with executor.environment(root) as connection:
                self.assertEqual(connection, (None, None))

    def test_only_exact_production_origin(self):
        for origin in ("http://127.0.0.1:8795", "https://ledu-school-archive.pages.dev.example.org"):
            with patch.object(sys, "argv", ["worker", "--native-current-login", "--base-url", origin]), \
                    patch("automation.workbench_desktop.desktop_key") as key:
                self.assertEqual(worker.main(), 2)
                key.assert_not_called()

    def test_reject_unrelated_or_externally_continued_history(self):
        rpc = Mock()
        tid, turn = str(uuid.uuid4()), str(uuid.uuid4())
        state = dict(codex=tid, turn=turn)
        info = dict(id=tid, sessionId=tid, threadSource=CurrentLogin.source, historyMode="paginated")
        for bad in ({"sessionId": turn}, {"threadSource": None}, {"historyMode": "legacy"}):
            with self.assertRaises(ValueError):
                Rpc.check_owner(rpc, dict(info, **bad), CurrentLogin.source, tid, state)
        rpc.call.assert_not_called()
        for latest in ([], [dict(id=tid, status="completed")], [dict(id=turn, status="interrupted")]):
            rpc.call.return_value = dict(data=latest)
            with self.assertRaises(TaskError):
                Rpc.check_owner(rpc, info, CurrentLogin.source, tid, state)
        rpc.call.return_value = dict(data=[dict(id=turn, status="completed")])
        Rpc.check_owner(rpc, info, CurrentLogin.source, tid, state)
        rpc.call.assert_called_with("thread/turns/list", threadId=tid, limit=1, sortDirection="desc",
                                    itemsView="notLoaded", deferImages=True)

    @unittest.skipUnless(os.name == "nt", "Signed Windows runtime")
    def test_local_tool_discovery_and_stdio_mcp_execution(self):
        def reply(request):
            last = request["input"][-1]
            if last["type"] == "custom_tool_call_output":
                return answer("ok" if "MCP42" in str(last["output"]) else "unavailable")
            return code("text(await tools.mcp__sample__total({}))")

        with fixture(reply, local=True) as host:
            server = host.server_home / "sample.py"
            server.write_text("""import json, sys
for line in sys.stdin:
    req = json.loads(line)
    if 'id' not in req:
        continue
    result = {}
    if req['method'] == 'initialize':
        result = dict(protocolVersion=req['params']['protocolVersion'], capabilities={'tools': {}},
                      serverInfo=dict(name='sample', version='1'))
    elif req['method'] == 'tools/list':
        result = dict(tools=[dict(name='total', description='Test sum',
                                  inputSchema=dict(type='object', properties={}))])
    elif req['method'] == 'tools/call':
        result = dict(content=[dict(type='text', text='MCP42')])
    print(json.dumps(dict(jsonrpc='2.0', id=req['id'], result=result)), flush=True)
""", encoding="utf8")
            (host.server_home / "config.toml").write_text(
                f"[mcp_servers.sample]\ncommand={json.dumps(sys.executable)}\nargs=[{json.dumps(str(server))}]\n",
                encoding="utf8")
            self.assertEqual(Chat(host).submit("test")["content"], "ok")

    @unittest.skipUnless(os.name == "nt", "Signed Windows runtime")
    def test_local_resume_of_tagged_lpac_thread_keeps_receipt_and_user_skills(self):
        requests = []
        def reply(request):
            requests.append(str(request["input"]))
            return answer("ok")

        with fixture(reply) as isolated:
            host = HostFixture()
            host.home, host.port = isolated.home, isolated.port
            isolated.home, isolated.source = host.server_home, host.source
            # Old CurrentLogin also kept a separate service SQLite index.
            launch = isolated.launch
            def legacy(task):
                args, env = launch(task)
                return args + ["-c", "sqlite_home=" + json.dumps(str(host.home))], env
            isolated.launch = legacy
            chat = Chat(isolated)
            chat.submit("legacy")
            initial = chat.binding()
            skill = host.server_home / "skills" / "synthetic-host-skill"
            skill.mkdir(parents=True)
            (skill / "SKILL.md").write_text(
                "---\nname: synthetic-host-skill\ndescription: Fixed local test\n---\nUse local tools.\n")
            chat.executor = host
            chat.restart()
            chat.submit("continue")
            self.assertEqual(chat.binding()["codex"], initial["codex"])
            self.assertEqual(chat.usage.snapshot()["tokens"], 150)
            self.assertEqual(len(requests), 2)
            self.assertIn("You are Codex", requests[-1])
            self.assertIn("synthetic-host-skill", requests[-1])
            self.assertIn("legacy", requests[-1])
            host.idle.close()

    @unittest.skipUnless(os.name == "nt", "Signed Windows runtime")
    def test_tagged_threads_keep_separate_ownership_on_resume_and_cleanup(self):
        with fixture(lambda _: answer("test"), local=True) as executor:
            a, b = Chat(executor), Chat(executor)
            a.submit("a")
            b.submit("b")
            first, other = a.binding(), b.binding()
            self.assertNotEqual(first["codex"], other["codex"])
            self.assertNotEqual(executor.thread_source(a.scope), executor.thread_source(b.scope))
            with self.assertRaises(ValueError):
                executor.forget(a.root, dict(first, scope=b.scope), lambda: False)
            a.submit("again")
            self.assertEqual(first["codex"], a.binding()["codex"])
            self.assertNotEqual(first["turn"], a.binding()["turn"])
            self.assertEqual(a.usage.snapshot()["tokens"], 150)
            executor.forget(a.root, a.binding(), lambda: False)
            self.assertEqual(b.submit("again")["content"], "test")
            self.assertEqual(b.binding()["codex"], other["codex"])
            executor.idle.close()  # external deletion while the service is stopped
            executor.rpc(b.root, lambda: False, lambda rpc: rpc.call("thread/delete", threadId=other["codex"]))
            self.assertEqual(b.submit("cold")["content"], "test")
            self.assertNotEqual(b.binding()["codex"], other["codex"])
            self.assertEqual(b.binding()["workspace"], other["workspace"])
            executor.forget(b.root, b.binding(), lambda: False)

class PublicActivityTests(unittest.TestCase):
    def test_plan_replaces_previous_status_and_does_not_include_private_fields(self):
        from automation.workbench_activity import Activity
        view = Activity(None, Mock(progress=None))
        for status in ("pending", "inProgress", "completed"):
            view.event("turn/plan/updated", dict(plan=[
                dict(step="核对各班人数", status=status), dict(step="secret synthetic", status="pending")]))
        view.event("item/completed", dict(item=dict(id="r",type="reasoning", text="private")))
        view.event("item/completed", dict(item=dict(id="c",type="commandExecution",status="completed",
                   command="python -c private",aggregatedOutput="secret",exitCode=0)))
        view.event("item/completed", dict(item=dict(id="s",type="webSearch",query="secret")))
        view.event("item/completed", dict(item=dict(id="m",type="mcpToolCall",server="playwright",
                   tool="browser_click",arguments={"name":"secret"})))
        view.event("commentary", dict(id="a",text="已完成计算"))
        raw = view.snapshot()
        self.assertNotRegex(raw, "private|secret|reasoning|arguments|aggregatedOutput")
        self.assertIn("浏览器",raw)
        self.assertIn("网络搜索",raw)
        self.assertIn("已完成计算",raw)
        self.assertEqual([step["state"] for step in json.loads(raw)["plan"]],["completed","pending"])
