"""Native execution using the already authenticated, registered Codex client.

Only the signed account process sees the normal Codex home. Its rollout and
image store belong to that account. The executor always has its own home.
"""
import json
from pathlib import Path
import re
import tempfile

from .workbench_desktop import cli_environment
from .workbench_execution import ExecutorOffline
from .workbench_native_images import image_access, remove_images
from .workbench_native_session import Native, check_home, command
from .workbench_official_skills import register


class CurrentLogin(Native):
    source = "ledu_workbench"
    # Never set "instructions", even to an empty string. That suppresses
    # the model's factory instructions on this CLI. Mask user additions only.
    account_overrides = ("notify=[]", 'developer_instructions=""', "features.mcp_connection_sharing=false")
    # These installed MCP servers must not start. Any unexpected active
    # server or newly discovered skill also blocks a turn before input.
    disabled_mcp = ("cloudflare", "node_repl", "wechat-devtools")

    def __init__(self):
        super().__init__()
        self.home = self.home.parent / "current-login" / "index"
        self.disabled = None
        self.profile_version = None

    @property
    def server_home(self):
        return Path.home() / ".codex"

    def profile_stamp(self):
        # Metadata only. Never load config/read or mcp list: both may
        # include private command arguments and authentication headers.
        try:
            info = (self.server_home / "config.toml").stat()
        except FileNotFoundError:
            return ()
        return info.st_ino, info.st_mtime_ns, info.st_size

    def verify_profile(self):
        if self.profile_version != self.profile_stamp():
            # Restart through a new empty-thread preflight before more work.
            raise ExecutorOffline

    def available(self):
        return super().available() and (self.profile_version is None or self.profile_version == self.profile_stamp())

    def launch(self, task):
        self.verify_profile()
        check_home(self.home)
        # The desktop can write settings newer than the packaged CLI.
        args = [v for v in command(self.cli, task) if v != "--strict-config"]
        args += ["--forced-login-method", "chatgpt", "-c", "sqlite_home=" + json.dumps(str(self.home))]
        for override in self.account_overrides:
            args.extend(["-c", override])
        for name in self.disabled_mcp:
            if not re.fullmatch("[a-zA-Z0-9_-]{1,64}", name):
                raise ValueError
            args.extend(["-c", f"mcp_servers.{name}.enabled=false"])
        if self.disabled:
            args.extend(["-c", self.disabled])
        return args, cli_environment(task)

    def ready(self, root):
        self.profile_version = self.profile_stamp()
        # Disable the discovered catalog for this process. Do not edit
        # desktop preferences or copy any login, user skill or session file.
        with tempfile.TemporaryDirectory(prefix="job-", dir=root) as folder:
            task = Path(folder)
            def paths(rpc):
                reply, = rpc.call("skills/list", cwds=[str(task)], forceReload=True)["data"]
                return [s["path"] for s in reply["skills"] if s["path"]]
            items = self.rpc(task, lambda: False, paths, 35)
            self.disabled = "skills.config=[" + ",".join(
                "{path=" + json.dumps(Path(p).as_posix()) + ",enabled=false}" for p in items) + "]"
        return super().ready(root)

    def guard(self, rpc, tid):
        super().guard(rpc, tid)
        self.verify_profile()

    def refresh_models(self, root, cancelled):
        # One additional read-only check on a transient discovery failure.
        # Never replay a turn, or bypass a sign-out or an exhausted account.
        try:
            super().refresh_models(root, cancelled)
        except (OSError, ValueError, TimeoutError):
            if cancelled():
                raise
            super().refresh_models(root, cancelled)

    def register(self, rpc, root):
        register(rpc, self.cli, root, allow_disabled=True)

    def image_scope(self, tid, child):
        # Rpc.open has verified the source and last turn, and guard has
        # checked the MCP catalog before this per-thread ACL is granted.
        return image_access(self.server_home, tid, child, bound_thread=tid)

    def delete_thread(self, rpc, tid, state):
        # Check the service marker even for a stale or corrupt binding.
        info = rpc.call("thread/read", threadId=tid, includeTurns=False)["thread"]
        if info["id"] != tid or info["sessionId"] != state["codex"]:
            raise ValueError
        if tid == state["codex"]:
            rpc.check_owner(info, self.thread_source(state["scope"]), tid, state, deleting=True)
        elif tid not in state.get("agents", {}) or not info["parentThreadId"]:
            raise ValueError
        rpc.call("thread/delete", threadId=tid)
        remove_images(self.server_home, tid, bound_thread=tid)
