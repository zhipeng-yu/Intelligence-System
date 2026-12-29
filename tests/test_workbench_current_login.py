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
    @unittest.skipUnless(os.name == "nt", "Signed Windows runtime")
    def test_native_input_without_presets_on_start_resume_restart_and_fork(self):
        from tests.test_workbench_branch import point, send

        requests, turns = [], []
        original = Rpc.call

        def observe(rpc, method, **params):
            if method in ("thread/start", "thread/resume", "thread/fork", "turn/start"):
                self.assertFalse({"baseInstructions", "developerInstructions"} & params.keys())
            if method == "turn/start":
                self.assertEqual(params["additionalContext"], {})
                turns.append(params["input"])
            return original(rpc, method, **params)

        def reply(req):
            requests.append(req)
            return answer("**原样**\n\n[来源](https://example.org)")

        with fixture(reply, local=True) as host, patch.object(Rpc, "call", observe):
            chat = Chat(host)
            texts = ["  讲一个太空故事。\n保留空格。  ", "三年级数学课件", "修改第二页"]
            for i, text in enumerate(texts):
                if i == 2:
                    host.idle.close()
                result = chat.submit(text)
                self.assertEqual(result["content"], "**原样**\n\n[来源](https://example.org)")
                self.assertEqual(chat.usage.snapshot()["tokens"], 150)
                if not i:
                    tid = chat.binding()["codex"]
                self.assertEqual(chat.binding()["codex"], tid)
            fork = Chat(host)
            fork.rows = chat.rows[:2]
            texts.append("改成诗歌")
            send(fork, texts[-1], branch=point(chat, 1))
            self.assertEqual(fork.binding()["forked_from"], tid)
            self.assertEqual(len(requests), len(texts))
            for text, data, req in zip(texts, turns, requests, strict=True):
                self.assertEqual(data, [{"type": "text", "text": text, "text_elements": []}])
                self.assertEqual(req["model"], "gpt-6.2-sol")
                self.assertEqual(req["reasoning"]["effort"], "medium")
                self.assertEqual(req.get("instructions"), requests[0].get("instructions"))
                self.assertEqual(req.get("text"), requests[0].get("text"))
                items = [(m.get("role"), p.get("text", "")) for m in req["input"]
                         for p in m.get("content", []) if isinstance(p, dict)]
                self.assertIn(("user", text), items)
                for marker in ("<ledu.web.delivery>", "<codex.work.prose>", "网页交付说明", "你是乐读 AI 工作台"):
                    self.assertFalse(any(marker in value for _, value in items), marker)

    @unittest.skipUnless(os.name == "nt", "Signed Windows runtime")
    def test_upgrade_clears_active_context_without_rewriting_old_thread_or_teacher_input(self):
        from tests.test_workbench_branch import send

        calls, inputs = [], []
        original = Rpc.call

        def previous_client(rpc, method, **params):
            if method == "turn/start":
                params["additionalContext"] = {"legacy.test": {"kind": "application", "value": "OLD_CANARY"}}
            return original(rpc, method, **params)

        def current_client(rpc, method, **params):
            if method == "turn/start":
                calls.append(params)
            return original(rpc, method, **params)

        def reply(req):
            inputs.append(str(req["input"]))
            return answer("ok")

        with fixture(reply, local=True) as host:
            chat = Chat(host)
            with patch.object(Rpc, "call", previous_client):
                chat.submit("FIRST_CANARY")
            tid = chat.binding()["codex"]
            self.assertIn("OLD_CANARY", inputs[0])
            host.idle.close()
            with patch.object(Rpc, "call", current_client):
                send(chat, "  第二轮  ", project_instructions="MY_PROJECT_CANARY")
                chat.submit("第三轮")
            self.assertEqual(chat.binding()["codex"], tid)
            self.assertEqual([p["additionalContext"] for p in calls], [{}, {}])
            self.assertEqual(calls[0]["input"][0]["text"], "  第二轮  ")
            self.assertIn("MY_PROJECT_CANARY", calls[0]["input"][1]["text"])
            self.assertEqual([p["text"] for p in calls[1]["input"]], ["第三轮"])
            self.assertNotIn("OLD_CANARY", str(calls))
            self.assertIn("FIRST_CANARY", inputs[-1])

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

    @unittest.skipUnless(os.name == "nt", "Windows mode")
    def test_default_production_entry_never_uses_legacy_executors(self):
        from automation.workbench_desktop import ORIGIN
        with patch("automation.workbench_desktop.desktop_key", return_value="synthetic"), \
                patch.object(worker, "enable_diagnostics") as diagnostics, \
                patch("automation.workbench_current_login.CurrentLogin") as executor, \
                patch.object(worker, "run", return_value=0) as run, patch.object(worker, "Site"):
            for mode in ([], ["--native-current-login"], ["--native"], ["--desktop"]):
                with patch.object(sys, "argv", ["worker", "--base-url", ORIGIN, *mode]):
                    self.assertEqual(worker.main(), 2 if mode in (["--native"], ["--desktop"]) else 0)
            self.assertEqual(run.call_count, 2)
            self.assertEqual(diagnostics.call_count, 2)
            self.assertEqual(executor.call_count, 2)
            self.assertIs(run.call_args.args[1], executor.return_value)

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
    def test_view_previews_freeze_only_successful_local_renders_and_tolerate_bad_images(self):
        import io
        from PIL import Image
        from automation.workbench_activity import Activity
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve() / "chat"
            root.mkdir()
            (root / "in").mkdir()
            source = root / "render.png"
            for path in (source, root / "in/000001.png", root.parent / "other.png"):
                Image.new("RGBA", (420, 180), (0, 0, 0, 0)).save(path)
            (root / "broken.png").write_bytes(b"broken")
            (root / "link.png").hardlink_to(root.parent / "other.png")
            file_id = str(uuid.uuid4())
            lease = Mock(progress=None, headers={})
            lease.cancelled.return_value = False
            site = worker.Site("http://127.0.0.1:8792", "x"*43, True)
            self.addCleanup(site.close)
            site.request = Mock(return_value={"ok":True, "previewId":file_id})
            view = Activity(site, lease)
            view.bind(None, root)
            start = dict(id="render", type="imageView", path=str(source))
            view.event("item/started", dict(item=start))
            view.event("item/completed", dict(item=dict(id="render", type="imageView")))
            view.event("item/completed", dict(item=dict(start, id="refused", status="failed")))
            view.event("item/completed", dict(item=start), "child")
            source.unlink()
            for i, path in enumerate(("broken.png", "../other.png", "in/000001.png", "link.png", "missing.png")):
                view.event("item/completed", dict(item=dict(id=str(i), type="imageView", path=path)))
            raw = view.snapshot(final=True)
            self.assertNotRegex(raw, "render.png|other.png|broken.png|previewPending")
            steps = json.loads(raw)["steps"]
            self.assertEqual(steps[0]["previewId"], file_id)
            self.assertTrue(all("previewId" not in row for row in steps[1:]))
            self.assertEqual(site.request.call_count, 1)
            with Image.open(io.BytesIO(site.request.call_args.args[1])) as image:
                self.assertEqual((image.format, image.size, image.getpixel((0,0))), ("JPEG", (420,180), (255,255,255)))

    def test_all_plan_agents_and_public_tool_details_without_reasoning_or_credentials(self):
        from automation.workbench_activity import Activity, REDACTED
        view = Activity(Mock(key="actual-synthetic-key"), Mock(progress=None))
        view.bind(None, Path.cwd())
        steps = ["Token: 10000000 点", "key: 中文释义", "https://example.org/lesson", "解释 Token 计费规则"]
        steps += [f"核对公式 {i}" for i in range(64)]
        view.event("turn/plan/updated", dict(plan=[dict(step=v,status="pending") for v in steps],
                                              explanation="参考 https://example.org/lesson"))
        for i in range(70):
            view.event("usage", i+1, str(i))
        item = dict(id="m",type="mcpToolCall",server="sample",tool="test")
        view.event("item/started",dict(item=item))
        view.tool_update("item/mcpToolCall/progress",dict(itemId="m",message="查询 10000000"))
        view.event("item/completed",dict(item=dict(item,arguments={"secret":"NO"},
                   result={"content":[dict(type="text", text="OK\nAuthorization: Bearer demo\nactual-synthetic-key")],
                           "_meta":{"private":"NO"}})))
        view.event("item/started",dict(item=dict(id="p",type="plan")))
        view.tool_update("item/plan/delta",dict(itemId="p",delta="计划\n公式"))
        view.event("item/completed",dict(item=dict(id="p",type="plan",text="计划\n公式")))
        result = json.loads(view.snapshot())
        self.assertEqual([r["title"] for r in result["plan"]],steps)
        self.assertEqual(len(result["agents"]),70)
        self.assertEqual(result["steps"][1]["detail"], "OK\n"+REDACTED+"\n"+REDACTED)
        self.assertEqual(result["steps"][2]["title"],"查询 10000000")
        self.assertEqual(result["steps"][3]["detail"],"计划\n公式")
        self.assertNotRegex(view.snapshot(),"actual-synthetic|Bearer|private|arguments|NO")

    def test_public_vocabulary_and_command_flags_are_distinct_from_credential_fields(self):
        from automation.workbench_activity import public_terminal, REDACTED
        for line in ("python -u compute.py", "Token: accounting", "key: internationalization",
                     "Token = 10000000", "https://example.org/20261225/key", "key: 中文释义"):
            self.assertEqual(public_terminal(line, None), line)
        for line in ("curl -u person:synthetic", '{"token":"synthetic"}', "token=abc",
                     "key: mixed-Case12345", "https://example.org/?token=abc", "Authorization: Bearer abc"):
            self.assertEqual(public_terminal(line, None), REDACTED)

    def test_terminal_projection_waits_for_lines_and_keeps_source_order(self):
        from automation.workbench_activity import Activity, REDACTED
        key, ticket = "fixture-credential-0001", "Q" * 43
        view = Activity(Mock(key=key), Mock(progress=None), dict(lease=ticket))
        view.bind(None, Path.cwd())
        start = dict(id="one", type="commandExecution", command="python run.py")
        view.event("item/started", dict(item=start))
        view.output_delta(dict(itemId="one", delta="\x1b[32m运行中\x1b[0m\r\nAuthoriz"))
        self.assertEqual(json.loads(view.snapshot())["steps"][0]["output"], "运行中")
        view.output_delta(dict(itemId="one", delta="ation: Bearer demo\n" + key + "\n" + ticket + "\n"))
        view.output_delta(dict(itemId="other", delta="never\n"))
        view.event("commentary", dict(id="second", text="见 https://example.org/doc"))
        digest = "0123456789abcdef" * 4
        view.output_delta(dict(itemId="one", delta=digest))
        view.event("item/completed", dict(item=dict(start, exitCode=2, durationMs=1300)))
        view.output_delta(dict(itemId="one", delta="late\n"))
        first, second = json.loads(view.snapshot(final=True))["steps"]
        self.assertEqual(first["output"], "\n".join(["运行中", REDACTED, REDACTED, REDACTED, digest]))
        self.assertEqual((first["command"], first["state"], first["exitCode"], first["durationMs"]),
                         ("python run.py", "failed", 2, 1300))
        self.assertEqual(second["title"], "见 https://example.org/doc")

    def test_large_stream_does_not_publish_a_cut_credential_or_claim_empty_output(self):
        from automation.workbench_activity import Activity, REDACTED
        view = Activity(None, Mock(progress=None))
        view.bind(None, Path.cwd())
        cmd = dict(id="c", type="commandExecution", command="python run.py")
        view.event("item/started", dict(item=cmd))
        view.output_delta(dict(itemId="c", delta="ok\r\n" + "x" * 47980 + "Authorization: Bearer sample"))
        view.output_delta(dict(itemId="c", delta="late\n"))
        view.event("item/completed", dict(item=dict(cmd, exitCode=0, aggregatedOutput="")))
        self.assertEqual(json.loads(view.snapshot())["steps"][0]["output"], "ok\n" + REDACTED + "\n")

    def test_only_an_authorized_attachment_has_an_image_link_and_reasoning_is_never_text(self):
        from automation.workbench_activity import Activity
        file = dict(id=str(uuid.uuid4()), name="参考.PNG", mime="image/png")
        view = Activity(None, Mock(progress=None), dict(native_files=4, messages=[dict(files=[file])]))
        view.bind(None, Path.cwd())
        private = dict(id="reason", type="reasoning", text="private", summary=["private"])
        view.event("item/started", dict(item=private))
        self.assertTrue(json.loads(view.snapshot())["thinking"])
        self.assertNotIn("private", view.snapshot())
        self.assertNotIn("thinking", view.snapshot(final=True))
        view.event("item/completed", dict(item=private))
        for i, path in enumerate(("in/000004.png", "in/000003.png", "../in/000004.png")):
            view.event("item/completed", dict(item=dict(id=str(i), type="imageView", path=path)))
        result = json.loads(view.snapshot())
        self.assertNotIn("thinking", result)
        self.assertEqual([s.get("fileId") for s in result["steps"]], [file["id"], None, None])

    def test_activity_preserves_long_output_and_message(self):
        from automation.workbench_activity import Activity, REDACTED
        view = Activity(None, Mock(progress=None))
        view.bind(None, Path.cwd())
        view.event("commentary", dict(id="a", text="详细说明" * 400))
        view.event("item/completed", dict(item=dict(id="b", type="commandExecution",
                   command="python run.py", aggregatedOutput="🎉" * 30000)))
        raw = view.snapshot(final=True)
        self.assertEqual(json.loads(raw)["steps"][1]["output"], "🎉" * 30000)
        self.assertEqual(json.loads(raw)["steps"][0]["title"], "详细说明" * 400)

    def test_plan_replaces_previous_status_and_does_not_include_private_fields(self):
        from automation.workbench_activity import Activity
        view = Activity(None, Mock(progress=None))
        for status in ("pending", "inProgress", "completed"):
            view.event("turn/plan/updated", dict(plan=[
                dict(step="核对各班人数", status=status), dict(step="解释 Token 计费规则", status="pending")]))
        view.event("item/completed", dict(item=dict(id="r",type="reasoning", text="private")))
        view.event("item/completed", dict(item=dict(id="c",type="commandExecution",status="completed",
                   command="python -c private",aggregatedOutput="secret",exitCode=0)))
        view.event("item/completed", dict(item=dict(id="s",type="webSearch",query="key: 中文释义",
            action={"url":"https://example.org/lesson"}, results=[{"title":"公开结果","snippet":"10000000 点","private":"secret"}])))
        view.event("item/completed", dict(item=dict(id="m",type="mcpToolCall",server="playwright",
                   tool="browser_click",arguments={"name":"secret"})))
        view.event("commentary", dict(id="a",text="已完成计算"))
        raw = view.snapshot()
        self.assertNotRegex(raw, "private|secret|reasoning|arguments|aggregatedOutput")
        self.assertIn("浏览器",raw)
        self.assertIn("网络搜索",raw)
        for term in ("key: 中文释义", "解释 Token 计费规则", "https://example.org/lesson", "公开结果", "10000000 点"):
            self.assertIn(term, raw)
        self.assertIn("已完成计算",raw)
        self.assertEqual([step["state"] for step in json.loads(raw)["plan"]],["completed","pending"])
