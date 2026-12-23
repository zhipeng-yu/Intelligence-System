"""Account-mode safety using temporary homes, mocks and a loopback provider."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

from automation.workbench_appserver import Rpc
from automation.workbench_current_login import CurrentLogin
from automation.workbench_execution import ExecutorOffline, TaskError
from automation import workbench_worker as worker
from tests.test_workbench_appserver import Chat
from tests.workbench_native_fixture import answer, fixture


class CurrentAccountTests(unittest.TestCase):
    def test_profile_change_requires_another_empty_preflight(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            class TestLogin(CurrentLogin):
                server_home = root
            with patch("automation.workbench_native_session.installed_cli", return_value=Path(sys.executable)):
                executor = TestLogin()
            executor.home = root / "service"
            executor.profile_version = executor.profile_stamp()
            with patch("automation.workbench_current_login.cli_environment", return_value={}):
                args, _ = executor.launch(root)
            self.assertFalse(any(s.startswith("instructions=") for s in args))
            for setting in CurrentLogin.account_overrides:
                self.assertIn(setting, args)
            for name in executor.disabled_mcp:
                self.assertIn(f"mcp_servers.{name}.enabled=false", args)
            self.assertTrue(executor.available())
            (root / "config.toml").write_text("[mcp_servers.new]\ncommand='example'\n")
            self.assertFalse(executor.available())
            with self.assertRaises(ExecutorOffline):
                executor.launch(root)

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
    def test_account_overrides_preserve_default_instructions(self):
        developer = []
        def reply(request):
            developer.append([item["content"] for item in request["input"]
                              if item.get("role") == "developer" and item["type"] == "message"])
            return answer("ok")

        for shared in (False, True):
            with fixture(reply) as executor:
                if shared:
                    launch = executor.launch
                    def account_launch(task):
                        args, env = launch(task)
                        args.extend(["-c", 'developer_instructions="personal-must-not-appear"'])
                        for setting in CurrentLogin.account_overrides:
                            args.extend(["-c", setting])
                        return args, env
                    executor.launch = account_launch
                Chat(executor).submit("test")
        self.assertEqual(len(developer), 2)
        self.assertTrue(any("You are Codex" in str(block) for block in developer[0]))
        self.assertTrue(developer[0] == developer[1])

    @unittest.skipUnless(os.name == "nt", "Signed Windows runtime")
    def test_tagged_threads_keep_separate_ownership_on_resume_and_cleanup(self):
        with fixture(lambda _: answer("test")) as executor:
            executor.source = CurrentLogin.source
            executor.delete_thread = CurrentLogin.delete_thread.__get__(executor)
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
            executor.rpc(b.root, lambda: False, lambda rpc: rpc.call("thread/delete", threadId=other["codex"]))
            self.assertEqual(b.submit("cold")["content"], "test")
            self.assertNotEqual(b.binding()["codex"], other["codex"])
            executor.forget(b.root, b.binding(), lambda: False)
