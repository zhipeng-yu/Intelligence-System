"""Fork real signed App Server threads with a temporary account and local replies."""
import os
import json
import threading
import unittest
from unittest.mock import patch

from automation.workbench_execution import Cancelled, TaskError
from tests.test_workbench_appserver import Chat, uid
from tests.workbench_native_fixture import answer, fixture, question


def send(chat, text, **fields):
    execute = chat.executor.execute

    def dispatch(*args, job, **kwargs):
        return execute(*args, job=dict(job, **fields), **kwargs)

    with patch.object(chat.executor, "execute", dispatch):
        chat.submit(text)
    return chat.usage.snapshot()["tokens"]


def point(source, position, status="completed"):
    return dict(scope=source.scope, thread_id=source.thread,
                head=source.rows[-1]["id"].rsplit("-", 1)[0],
                position=position, turns=(len(source.rows) + 1) // 2, status=status,
                prior=source.rows[2 * position - 2]["id"][:-5] if position else None)


@unittest.skipUnless(os.name == "nt", "requires signed Windows App Server")
class NativeBranch(unittest.TestCase):
    def setUp(self):
        self.calls = []

        def reply(req):
            questions = [p["text"].splitlines()[0] for m in req["input"] if m.get("role") == "user"
                         for p in m["content"] if p.get("text", "").startswith("Q-")]
            self.calls.append(questions)
            return question(req) if questions[-1] == "Q-INTERRUPT" else answer("ok")

        self.host = self.enterContext(fixture(reply, local=True, port=8933))
        self.source = Chat(self.host)
        self.source.submit("Q-ONE")

    def test_fork_first_turn_and_prefix_once_with_independent_continuation(self):
        source = self.source
        source.submit("Q-TWO")
        source.submit("Q-THREE")
        parent = source.binding()
        first = Chat(self.host)
        self.assertEqual(send(first, "Q-FIRST", branch=point(source, 0)), 150)
        self.assertEqual(self.calls[-1], ["Q-FIRST"])
        edited = Chat(self.host)
        edited.rows = source.rows[:2]
        self.assertEqual(send(edited, "Q-EDIT", branch=point(source, 1)), 150)
        self.assertEqual(self.calls[-1], ["Q-ONE", "Q-EDIT"])
        self.assertEqual(edited.binding()["forked_from"], parent["codex"])
        self.assertEqual(source.binding(), parent)
        source.submit("Q-ORIGINAL")
        self.assertEqual(self.calls[-1], ["Q-ONE", "Q-TWO", "Q-THREE", "Q-ORIGINAL"])
        self.assertEqual(send(edited, "Q-FOLLOW", branch_chat=True), 150)
        self.assertEqual(self.calls[-1], ["Q-ONE", "Q-EDIT", "Q-FOLLOW"])
        for chat in (first, edited, source):
            self.host.forget(chat.root, chat.binding(), lambda: False)

    def test_mismatched_stop_resumes_once_and_repeated_failed_branches_use_only_their_prefix(self):
        s = self.source
        s.submit("Q-STOPPED")
        old = s.binding()
        changed = dict(old, interrupted=True, total=0, turn=uid())
        (self.host.states / (s.scope + ".json")).write_text(json.dumps(changed))
        s.rows[-1].update(content="stopped", system_status=True)
        s.submit("Q-RESUME")
        self.assertNotEqual(s.binding()["codex"], old["codex"])
        self.assertEqual(s.binding()["workspace"], old["workspace"])
        self.assertEqual(self.calls[-1], ["Q-RESUME"])
        self.assertEqual(s.usage.snapshot()["tokens"], 150)
        # The recovered thread starts after the website's first two turns.
        b = Chat(self.host)
        b.rows = s.rows[:4]
        send(b, "Q-EDIT", branch=dict(point(s,2), verified_prefix=True))
        self.assertEqual(self.calls[-1], ["Q-EDIT"])
        for _ in range(2):
            # A failed fork before turn/start never created a binding.
            failed = Chat(self.host)
            failed.rows = b.rows[:4] + [dict(id=uid()+"-user")]
            retry = Chat(self.host)
            retry.rows = failed.rows[:4]
            send(retry, "Q-RETRY", branch=dict(point(failed, 2, "failed"), verified_prefix=True))
            saved = retry.binding()
            index = (self.host.workspaces / retry.scope / saved["workspace"] / "in/000000.txt").read_text(encoding="utf-8")
            self.assertIn("Q-STOPPED", index)
            self.assertNotIn("Q-RESUME", index)
            self.assertEqual(self.calls[-1], ["Q-RETRY"])
            b = retry
        self.assertEqual(len(self.calls),6)

    def test_existing_branch_cold_recovery_uses_only_its_own_confirmed_transcript(self):
        source = self.source
        source.submit("Q-OTHER")
        edited = Chat(self.host)
        edited.rows = source.rows[:2]
        send(edited, "Q-EDIT", branch=point(source, 1))
        original = edited.binding()
        edited.rows[2]["supplements"] = [dict(kind="answer",question="Which?",text="  VALUE37\n"),
                                         dict(kind="steer",text="ADD91")]
        self.host.idle.close()
        self.host.rpc(edited.root, lambda: False, lambda rpc: rpc.call("thread/delete",threadId=original["codex"]))
        send(edited, "Q-CONTINUE", branch_chat=True)
        saved = edited.binding()
        self.assertNotEqual(saved["codex"], original["codex"])
        index = (self.host.workspaces / edited.scope / saved["workspace"] / "in/000000.txt").read_bytes().decode()
        self.assertIn("  VALUE37\n",index)
        self.assertLess(index.index("VALUE37"),index.index("ADD91"))
        self.assertNotIn("Q-OTHER",index)
        self.assertEqual(self.calls[-1], ["Q-CONTINUE"])

    def test_missing_native_history_never_reconstructed_for_a_branch(self):
        source = self.source
        source.submit("Q-TWO")
        parent = source.binding()
        self.host.idle.close()
        self.host.rpc(source.root, lambda: False, lambda rpc: rpc.call("thread/delete", threadId=parent["codex"]))
        with self.assertRaisesRegex(TaskError, "官方会话"):
            send(Chat(self.host), "Q-INVALID", branch=point(source, 1))
        self.assertEqual(len(self.calls), 2)

    def test_before_start_failure_keeps_through_last_successful_turn(self):
        source = self.source
        dest = Chat(self.host)
        dest.rows = source.rows[:]
        source.rows.append(dict(id=uid() + "-user"))
        failed = point(source, 1, "failed")
        with self.assertRaisesRegex(TaskError, "官方会话"):
            send(Chat(self.host), "Q-INVALID", branch=dict(failed, prior=uid()))
        self.assertEqual(send(dest, "Q-RETRY", branch=failed), 150)
        self.assertEqual(self.calls, [["Q-ONE"], ["Q-ONE", "Q-RETRY"]])

    def test_interrupted_native_turn_is_excluded_from_retry(self):
        source = self.source
        lost = threading.Event()

        def poll(fields):
            lost.set()
            return {"answers": ["周二"]}

        with self.assertRaises(Cancelled):
            source.submit("Q-INTERRUPT", cancelled=lost.is_set, poll_question=poll)
        self.assertEqual(source.binding()["total"], 0)
        dest = Chat(self.host)
        dest.rows = source.rows[:2]
        self.assertEqual(send(dest, "Q-RETRY", branch=point(source, 1, "failed")), 150)
        self.assertEqual(self.calls[-1], ["Q-ONE", "Q-RETRY"])
