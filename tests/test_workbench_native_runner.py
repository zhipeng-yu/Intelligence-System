"""Synthetic manifests and the signed Windows loopback fixture. No paid requests."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

from tests.workbench_bench import native_runner as driver
from tests.workbench_bench.native_compare import prepare, report


class LocalDriver(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "run"
        prepare(self.root)
        self.native = self.root / "native"

    def test_invalid_inputs_cannot_start_a_turn(self):
        source = self.root / "tasks.json"
        data = json.loads(source.read_bytes())
        data[0]["files"] = ["untrusted-path"]
        driver.save(source, data)
        with patch.object(driver.Preview, "request") as http:
            for ids in ([1], [51], [54, 54], [71], [100]):
                with self.assertRaises(driver.Stop):
                    driver.run(self.root, 8999, ids)
            http.assert_not_called()

    def test_stop_after_seventy_and_no_post_with_lost_receipt(self):
        with patch.object(driver, "run_one", return_value="completed") as run:
            driver.run(self.root, 8999, [70, 71])
            self.assertEqual(run.call_count, 1)
        with patch.object(driver.Preview, "ready"), patch.object(driver.Preview, "submit",
                side_effect=TimeoutError) as submit:
            with self.assertRaises(TimeoutError):
                driver.run(self.root, 8999, [54])
            state = json.loads((self.native / ".request-54.json").read_bytes())
            self.assertEqual(submit.call_args.args[0]["request_id"], state["request_id"])
            with patch.object(driver.Preview, "json", side_effect=driver.Stop) as fetch:
                with self.assertRaises(driver.Stop):
                    driver.run(self.root, 8999, [54])
                fetch.assert_called_once_with("requests/" + state["request_id"])
            submit.assert_called_once()

    def test_event_file_distinguishes_missing_empty_and_sanitized(self):
        key = str(uuid.uuid4())
        self.assertIsNone(driver.events(self.native, key))
        folder = self.native / "events"
        folder.mkdir()
        path = folder / (key + ".jsonl")
        path.touch()
        self.assertEqual(driver.events(self.native, key), [])
        row = dict(event="tool_done", name="commandExecution", elapsed=53, status="completed")
        path.write_text(json.dumps(dict(row, command="discard", arguments="discard")) + "\n")
        self.assertEqual(driver.events(self.native, key), [row])

    @unittest.skipUnless(os.name == "nt", "requires Windows Codex primary runtime")
    def test_canned_responses_resume_downloads_and_keep_the_same_preview_after_restart(self):
        env = {k: os.environ[k] for k in ("SystemRoot", "USERPROFILE", "LOCALAPPDATA", "PATH")}
        (self.native / "events").mkdir()
        env.update(LEDU_PREVIEW_PORT="0", TMP=str(self.tmp), TEMP=str(self.tmp),
                   LEDU_BENCH_EVENTS=str(self.native / "events"))
        server = subprocess.Popen(
            ["node", "tests/preview-server.mjs", "--workbench-demo", "--native-fixture", "--exit-on-stdin-close"],
            cwd=Path(__file__).resolve().parents[1], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            port = int(server.stdout.readline().split(b":")[-1])
            site = driver.Preview(port, False)
            site.ready()
            self.assertEqual(site.generation, 1)
            attachment = self.tmp / "合成示例.txt"
            attachment.write_text("验收用合成材料", encoding="utf8")
            task, = driver.suite(self.root, [58], None)
            task["files"] = [str(attachment)]
            task["inputSha256"] = driver.fingerprint(task)
            driver.run_one(site, self.native, task)
            done, _, files, ok = driver.attempt(self.native, 58)
            self.assertTrue(ok)
            self.assertEqual(done["source"], "fixture")
            self.assertEqual(done["clock"], "submit-api-download")
            self.assertTrue(any(e["name"] == "commandExecution" and e["status"] == "completed"
                                for e in done["events"]))
            self.assertLessEqual(done["firstVisibleMs"], done["downloadedMs"])
            self.assertEqual({p.suffix for p in files}, {".xlsx", ".png"})
            self.assertEqual(report(self.root)["paired"], 0)
            driver.run_one(site, self.native, task)
            self.assertEqual(site.json("status")["quota"]["used"], 300)
            server.stdin.write(b"restart\n")
            server.stdin.flush()
            site.ready(1)
            self.assertEqual(site.generation, 2)
            driver.run(self.root, port, [59])
            ids = [json.loads((self.native / f".request-{n}.json").read_bytes()) for n in (58, 59)]
            self.assertEqual(ids[0]["thread_id"], ids[1]["thread_id"])
            self.assertNotEqual(ids[0]["request_id"], ids[1]["request_id"])
            self.assertEqual(driver.attempt(self.native, 59)[0]["previous"], 58)
        finally:
            server.stdin.close()
            self.assertEqual(server.wait(timeout=20), 0)
            server.stdout.close()
