"""Run the official local Codex environment under the signed-in Windows account."""
from functools import partial
import json
import os
from pathlib import Path

from .workbench_execution import contain_windows_process
from .workbench_live_server import IdleServers, Server
from .workbench_native_images import remove_images
from .workbench_network import inherit_https_proxy
from .workbench_native_session import Native, check_home


def local_environment(home):
    # A supervisor started inside Codex must not impersonate its parent turn
    # or hand the website credential to a nested CLI. Keep the user's PATH,
    # profile, package directories, installed applications and system proxy.
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("CODEX_", "WORKBENCH_"))
           and k.upper() not in ("OPENAI_API_KEY", "OPENAI_BASE_URL")}
    env["CODEX_HOME"] = str(home)
    inherit_https_proxy(env)
    return env


class CurrentLogin(Native):
    source = "ledu_workbench"
    local = True
    uses_manifest = True
    contain = staticmethod(partial(contain_windows_process, limit_memory=False))

    def __init__(self):
        super().__init__()
        self.idle = IdleServers()
        # Keep existing thread receipts, workspaces and the service index.
        self.home = self.home.parent / "current-login" / "index"

    @property
    def server_home(self):
        return Path.home() / ".codex"

    def launch(self, task):
        check_home(self.home)
        args = [str(self.cli), "app-server", "--stdio", "--log-dir", str(task),
                "--forced-login-method", "chatgpt",
                "-c", "model_provider=" + json.dumps(self.provider),
                "-c", "sqlite_home=" + json.dumps(str(self.home)),
                "-c", "features.default_mode_request_user_input=true",
                "-c", 'web_search="live"']
        return args, local_environment(self.server_home)

    def turn_rpc(self, task, cancelled, run, state):
        key = state["scope"]
        server = self.idle.take(key) or Server(self, task.parent)
        try:
            reply, reuse = server.run(cancelled, run)
            if reuse and not cancelled():
                self.idle.put(key, server)
                server = None
            return reply
        finally:
            if server:
                server.close()

    def forget(self, task, state, cancelled, *, keep_workspace=False):
        idle = self.idle.take(state["scope"])
        if idle:
            idle.close()
        super().forget(task, state, cancelled, keep_workspace=keep_workspace)

    def refresh_models(self, root, cancelled):
        # One additional read-only check on a transient discovery failure.
        # Never replay a turn, or bypass a sign-out or an exhausted account.
        try:
            super().refresh_models(root, cancelled)
        except (OSError, ValueError, TimeoutError):
            if cancelled():
                raise
            super().refresh_models(root, cancelled)

    def delete_thread(self, rpc, tid, state):
        # Check the service marker even for a stale or corrupt binding.
        info = rpc.call("thread/read", threadId=tid, includeTurns=False)["thread"]
        if info["id"] != tid:
            raise ValueError
        if tid == state["codex"]:
            rpc.check_owner(info, self.thread_source(state["scope"]), tid, state, deleting=True)
        else:
            # After restart App Server can report the child itself as sessionId.
            # Its recorded id and parent must still belong to this verified tree.
            agents = state.get("agents", {})
            parent = info["parentThreadId"]
            if (tid not in agents or info["sessionId"] not in (tid, state["codex"])
                    or parent == tid or parent != state["codex"] and parent not in agents):
                raise ValueError
        rpc.call("thread/delete", threadId=tid)
        remove_images(self.server_home, tid, bound_thread=tid)
