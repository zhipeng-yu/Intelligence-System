"""Real Windows Codex compaction with synthetic loopback responses.

Only the test provider sees a reduced threshold. This checks turn routing,
history replacement and usage accounting, not live summarization quality,
the service's hosted compact endpoint or the normal production threshold.
"""
import os
import unittest

from tests.test_workbench_appserver import Chat
from tests.workbench_native_fixture import answer, fixture


@unittest.skipUnless(os.name == "nt", "requires Windows Codex and its primary runtime")
class NativeCompaction(unittest.TestCase):
    def test_resumed_turns_auto_compact_and_bill_each_receipt_once(self):
        prompts = ("synthetic-prompt-A", "synthetic-prompt-B", "synthetic-prompt-C")
        replies = ("visible-answer-A", "compact-marker-A", "visible-answer-B",
                   "compact-marker-B", "visible-answer-C")
        observed, events = [], []

        def reply(request):
            # Retain only canary membership, never payloads or instructions.
            items = str(request["input"])
            observed.append({marker for marker in prompts + replies if marker in items})
            return answer(replies[len(observed) - 1] if len(observed) <= len(replies) else "unexpected")

        with fixture(reply, observe=events.append) as executor:
            original = executor.launch

            def launch(task):
                args, env = original(task)
                # Every canned response reports 150 tokens. The official
                # server decides when and how to compact the prior turn.
                return [*args, "-c", "model_auto_compact_token_limit=140"], env

            executor.launch = launch
            chat = Chat(executor)
            thread = None
            for i, prompt in enumerate(prompts):
                result = chat.submit(prompt)
                self.assertEqual(result["content"], replies[2 * i])
                state = chat.binding()
                thread = thread or state["codex"]
                self.assertEqual(state["codex"], thread)
                self.assertEqual(state["total"], 150 * (2 * i + 1))
                self.assertEqual(chat.usage.snapshot(), {
                    "tokens": 150 if i == 0 else 300, "images": 0, "complete": True,
                })
                compact = [e for e in events if e["name"] == "contextCompaction"]
                self.assertEqual(len(compact), i)
                for event in compact:
                    self.assertEqual((event["event"], event["status"]), ("tool_done", "completed"))
                    self.assertGreaterEqual(event["elapsed"], 0)

            # Each compaction uses the previous reply. The next answer sees
            # its new summary and all user prompts, without the old reply.
            self.assertEqual(observed, [
                {prompts[0]},
                {prompts[0], replies[0]},
                {*prompts[:2], replies[1]},
                {*prompts[:2], replies[1], replies[2]},
                {*prompts, replies[3]},
            ])
            self.assertNotIn("compact-marker", "".join(chat.stream))
