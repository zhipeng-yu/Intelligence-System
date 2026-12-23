"""Explicit local-only benchmark options. No production origin or credentials."""
import json
import os
from pathlib import Path
import re
import sys
import threading

from automation.workbench_current_login import CurrentLogin
from automation.workbench_native_session import Native, identifier
from automation.workbench_worker import Site, run, watch_input


def recorder(job):
    base = os.environ.get("LEDU_BENCH_EVENTS")
    if not base:
        return None
    root = Path(base)
    if (not root.is_absolute() or root.resolve(strict=True) != root or root.name != "events"
            or root.parent.name != "native"):
        raise ValueError
    path = root / (identifier(job["native_request_id"]) + ".jsonl")
    path.touch(exist_ok=False)

    def append(event):
        if event["event"] != "tool_done":
            return
        row = {k: event[k] for k in ("event", "name", "status", "elapsed")}
        if not all(re.fullmatch("[a-zA-Z_]{1,64}", row[k]) for k in ("name", "status")):
            return
        with path.open("a", encoding="utf8") as out:
            out.write(json.dumps(row) + "\n")
    return append


class DedicatedPreview(Native):
    recorder = staticmethod(recorder)

    def __init__(self, port):
        super().__init__()
        self.home = self.home.parent / "preview" / "codex"
        self.storage = self.home.parent / str(port)


class SignedPreview(CurrentLogin):
    """Use the same account boundary as production with separate synthetic bindings."""
    source = "ledu_workbench_preview"
    recorder = staticmethod(recorder)

    def __init__(self, port):
        super().__init__()
        self.home = self.home.parents[1] / "preview" / "signed" / str(port) / "codex"
        self.disabled_mcp = tuple(os.environ["LEDU_DISABLE_MCP"].split(","))


if __name__ == "__main__":
    site = Site(sys.argv[1], os.environ.pop("WORKBENCH_WORKER_KEY"), True)
    stop = threading.Event()
    threading.Thread(target=watch_input, args=(stop,), daemon=True).start()
    executor = (SignedPreview if sys.argv[2:] == ["--desktop-login"] else DedicatedPreview)(site.port)
    sys.exit(run(site, executor, stop))
