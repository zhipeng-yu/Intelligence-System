"""Explicit local-only benchmark options. No production origin or credentials."""
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import threading

from automation.workbench_desktop import cli_environment
from automation.workbench_native_images import image_access
from automation.workbench_native_session import Native, check_home, command, identifier
from automation.workbench_official_skills import register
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


class SignedPreview(Native):
    """Synthetic site only. The installed CLI owns its authenticated session.
    No personal account material is read, copied, or mounted into the executor.
    """
    recorder = staticmethod(recorder)

    def __init__(self, port):
        super().__init__()
        self.home = self.home.parent / "preview" / "signed" / str(port) / "codex"
        self.disabled = None

    @property
    def server_home(self):
        return Path.home() / ".codex"

    def launch(self, task):
        check_home(self.home)
        # The desktop config may contain newer keys this CLI does not know.
        args = [v for v in command(self.cli, task) if v != "--strict-config"]
        args += ["--forced-login-method", "chatgpt", "-c", "sqlite_home=" + json.dumps(str(self.home))]
        for name in os.environ["LEDU_DISABLE_MCP"].split(","):
            if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", name):
                raise ValueError
            args.extend(["-c", f"mcp_servers.{name}.enabled=false"])
        if self.disabled:
            args.extend(["-c", self.disabled])
        return args, cli_environment(task)

    def ready(self, root):
        # Ask the official catalog for paths only, then mask all user skill
        # paths for the lifetime of this subprocess, never change user settings.
        with tempfile.TemporaryDirectory(prefix="job-", dir=root) as folder:
            task = Path(folder)
            def paths(rpc):
                reply, = rpc.call("skills/list", cwds=[str(task)], forceReload=True)["data"]
                return [s["path"] for s in reply["skills"] if s["path"]]
            items = self.rpc(task, lambda: False, paths, 35)
            self.disabled = "skills.config=[" + ",".join(
                "{path=" + json.dumps(Path(p).as_posix()) + ",enabled=false}" for p in items) + "]"
        return super().ready(root)

    def register(self, rpc, root):
        register(rpc, self.cli, root, allow_disabled=True)

    def image_scope(self, tid, child):
        # Only after the new synthetic thread or its exact binding and its
        # disabled MCP catalog have both been verified. No parent directory ACL.
        return image_access(self.server_home, tid, child, test_thread=tid)


if __name__ == "__main__":
    site = Site(sys.argv[1], os.environ.pop("WORKBENCH_WORKER_KEY"), True)
    stop = threading.Event()
    threading.Thread(target=watch_input, args=(stop,), daemon=True).start()
    executor = (SignedPreview if sys.argv[2:] == ["--desktop-login"] else DedicatedPreview)(site.port)
    sys.exit(run(site, executor, stop))
