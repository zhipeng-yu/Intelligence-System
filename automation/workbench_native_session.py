"""Persistent Codex threads and workspaces, one App Server per live lease."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import stat
import shutil
import tempfile
import threading
import time
import uuid

from .workbench_appserver import MissingCut, MissingThread, Rpc, TurnMismatch, identifier, public_text
from .workbench_desktop import WORKBENCH_DEFAULT, cli_environment, installed_cli
from .workbench_execution import (
    Cancelled, ExecutorOffline, TaskError,
    contain_windows_process, helper, resolve_options,
)
from .workbench_models import discover, exchange
from .workbench_native_files import candidates, collect
from .workbench_native_inputs import inputs
from .workbench_native_images import image_access, remove_images, store_images
from .workbench_workspace import restore, save_workspace, safe_info


UNRESPONSIVE = "原生处理程序未能及时响应，本次处理已中断。"


def dedicated_home():
    return Path(os.environ["LOCALAPPDATA"]) / "LeduWorkbench" / "native" / "codex"


def check_home(home):
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    if (home.resolve() != home or home == Path.home() / ".codex"
            or any((home / name).exists() for name in
                   ("config.toml", "AGENTS.md", "AGENTS.override.md", "hooks.json"))):
        raise ExecutorOffline


def command(cli, cwd, provider="openai"):
    # Do not load local MCP, credentials, plugins, memories, personal skills
    # or desktop control. Keep native code mode, shell, patch and view_image.
    # With goals enabled this CLI starts additional turns after turn/completed,
    # outside the teacher's current lease and cumulative usage snapshot.
    disabled = ("goals hooks memories apps plugins remote_plugin browser_use browser_use_external "
                "browser_use_full_cdp_access computer_use in_app_browser in_app_local_automation "
                "external_agent_memory_import shell_snapshot shell_snapshot_v2 "
                "skill_mcp_dependency_install").split()
    settings = {
        "model_provider": provider, "analytics.enabled": False, "history.persistence": "none",
        "project_doc_max_bytes": 0, "skills.bundled.enabled": False,
        "features.skip_host_skill_discovery": True, "features.image_generation": True,
        "features.default_mode_request_user_input": True,
        "web_search": "live", **{"features." + name: False for name in disabled},
    }
    args = [str(cli), "app-server", "--stdio", "--log-dir", str(cwd), "--strict-config"]
    for key, value in settings.items():
        args.extend(("-c", key + "=" + json.dumps(value, ensure_ascii=False)))
    return args + ["-c", "mcp_servers={}", "-c", "plugins={}"]


def save(path, data):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf8") as stream:
        json.dump(data, stream, separators=(",", ":"))
    temporary.replace(path)


def prune(directory, keep=None):
    # Only host-created copies below this scope. Never follow a reparse point.
    if not directory.exists():
        return
    if (not re.fullmatch("[0-9a-f]{64}", directory.name)
            or not stat.S_ISDIR(safe_info(directory).st_mode)):
        raise ValueError
    for child in directory.iterdir():
        if child != keep:
            identifier(child.name)
            if not stat.S_ISDIR(safe_info(child).st_mode):
                raise ValueError
            shutil.rmtree(child)
    if not keep:
        directory.rmdir()


class Native:
    demo = False
    uses_native = uses_history = uses_progress = uses_usage = True
    provider = "openai"
    source = None
    local = False
    contain = staticmethod(contain_windows_process)

    def __init__(self, *, observe=None):
        self.cli = installed_cli()
        self.home = dedicated_home()
        self.catalog = []
        self.observe = observe
        self.storage = None
        self.busy = set()
        self.lock = threading.Lock()

    @property
    def states(self):
        return (self.storage or self.home.parent) / "bindings"

    @property
    def workspaces(self):
        return self.states.parent / "workspaces"

    @property
    def server_home(self):
        return self.home

    @contextlib.contextmanager
    def environment(self, root):
        if self.local:
            # Local is built into the signed App Server. No extra exec-server,
            # runtime installation, socket, proxy or filesystem grants.
            yield None, None
            return
        from .workbench_bridge import bridge
        from .workbench_container import container
        with container(self.cli, root) as child, bridge(child) as connection:
            yield child, connection

    def register(self, rpc, root):
        if not self.local:
            from .workbench_official_skills import register
            register(rpc, self.cli, root)

    def guard(self, rpc, tid):
        if self.local:
            return
        status = rpc.call("mcpServerStatus/list", threadId=tid, detail="toolsAndAuthOnly")
        if status.get("nextCursor") or any(s.get("runtimeStatus") != "disabled" or s["tools"]
                                           for s in status["data"]):
            raise ValueError

    def image_scope(self, tid, child):
        if self.local:
            return contextlib.nullcontext()
        return image_access(self.home, tid, child)

    def recorder(self, job):
        return self.observe

    def thread_source(self, scope):
        if not self.source:
            return None
        if not re.fullmatch("[a-f0-9]{64}", scope):
            raise ValueError
        return f"{self.source}_{scope}"

    def available(self):
        return self.cli.is_file()

    def ready(self, root):
        check_home(self.home)
        for directory in (self.states, self.workspaces):
            directory.mkdir(exist_ok=True, parents=True, mode=0o700)
            if not stat.S_ISDIR(safe_info(directory).st_mode):
                return False
        with tempfile.TemporaryDirectory(prefix="job-", dir=root) as folder:
            task = Path(folder)
            # Exercise the selected execution path without starting a turn.
            work = task / "work"
            work.mkdir()
            with self.environment(work) as (_, connection):
                def probe(rpc):
                    self.register(rpc, work)
                    if self.source:
                        # Check the same account and tagged thread as a real task.
                        self.authenticate(rpc)
                        tid, _ = rpc.open(connection, work, self.server_home, self.provider,
                                          *WORKBENCH_DEFAULT, None, source=self.thread_source(uuid.uuid4().hex * 2))
                        try:
                            self.guard(rpc, tid)
                        finally:
                            rpc.call("thread/delete", threadId=tid)
                        return True
                    rpc.call("environment/add", environmentId="ledu", **connection)
                    rpc.call("environment/info", environmentId="ledu")
                    return rpc.call("environment/status", environmentId="ledu")["status"] == "ready"
                return (self.rpc(task, lambda: False, probe, 120 if self.local else 60 if self.source else 30)
                        and helper(task, {"action": "check"}, lambda: False).get("ok") is True)

    def launch(self, task):
        check_home(self.home)
        env = cli_environment(task)
        env["CODEX_HOME"] = str(self.home)
        return command(self.cli, task, self.provider), env

    def rpc(self, task, cancelled, fn, timeout=None):
        args, env = self.launch(task)
        server = None
        startup = time.monotonic() + 60

        def stop():
            if cancelled():
                return True
            if timeout is not None:
                return False
            current = server
            if current is None:
                return time.monotonic() >= startup
            if current.failure or not current.healthy():
                current.finished.set()
                return True
            return False

        def handle(child):
            nonlocal server
            rpc = Rpc(child, cancelled)
            server = rpc
            try:
                return fn(rpc)
            except (TaskError, Cancelled, MissingThread) as error:
                return error
            finally:
                rpc.finished.set()

        try:
            reply = exchange(args, task, env, stop, timeout, handle, contain=self.contain)
        except TimeoutError:
            if server and server.failure and not cancelled():
                raise server.failure from None
            raise
        if isinstance(reply, Exception):
            raise reply
        return reply

    def authenticate(self, rpc, check_limits=False):
        return rpc.login(check_limits)

    def refresh_models(self, root, cancelled):
        with tempfile.TemporaryDirectory(prefix="job-", dir=root) as folder:
            task = Path(folder)
            self.rpc(task, cancelled, lambda rpc: self.authenticate(rpc, True), 45)
            args, env = self.launch(task)
            rows = discover(args, task, env, cancelled, contain=self.contain)
        model, effort = WORKBENCH_DEFAULT
        for row in rows:
            row["is_default"] = row["id"] == model and effort in row["efforts"]
            if row["is_default"]:
                row["default_effort"] = effort
        if not any(row["is_default"] for row in rows):
            raise ExecutorOffline
        self.catalog = rows

    def forget(self, task, state, cancelled, *, keep_workspace=False):
        def remove(rpc):
            if self.source:
                # Never remove children or images of an unverified root.
                tid = identifier(state["codex"])
                try:
                    info = rpc.call("thread/read", threadId=tid, includeTurns=False)["thread"]
                except MissingThread:
                    return True
                rpc.check_owner(info, self.thread_source(state["scope"]), tid, state, deleting=True)
            for tid in [*reversed(state.get("agents", {})), state["codex"]]:
                with contextlib.suppress(MissingThread):
                    self.delete_thread(rpc, identifier(tid), state)
                if not self.source:
                    remove_images(self.home, tid)
            return True
        self.rpc(task, cancelled, remove, 45)
        if not keep_workspace:
            prune(self.workspaces / state["scope"])

    def delete_thread(self, rpc, tid, state):
        rpc.call("thread/delete", threadId=tid)

    @contextlib.contextmanager
    def exclusive(self, scope):
        if not re.fullmatch("[0-9a-f]{64}", scope):
            raise ValueError
        with self.lock:
            if scope in self.busy:
                raise ValueError
            self.busy.add(scope)
        try:
            yield self.states / (scope + ".json")
        finally:
            with self.lock:
                self.busy.remove(scope)

    def sweep(self, site, root, stop):
        # A missing/failed response is never permission to delete. Recheck the
        # local binding inside the lock so an old reply cannot drop a new turn.
        while not stop.is_set():
            try:
                paths = list(self.states.glob("*.json"))
                for pos in range(0, len(paths), 32):
                    if stop.is_set():
                        return
                    states = []
                    for p in paths[pos:pos+32]:
                        with contextlib.suppress(ValueError, OSError, KeyError, TypeError):
                            if time.time() - p.stat().st_mtime > 120:
                                state = json.loads(p.read_bytes())
                                if state["scope"] == p.stem and all(k in state for k in
                                        ("thread_id", "job_id", "files", "codex", "total")):
                                    states.append(state)
                    if not states:
                        continue
                    entries = [{k: s[k] for k in ("scope", "thread_id", "job_id", "files")} for s in states]
                    flags = {"workspace": True} if self.local else {}
                    keep = site.post("native-check", {"entries": entries, "retain_running": True, **flags})["keep"]
                    if not isinstance(keep, list):
                        continue
                    for state in states:
                        if state["job_id"] in keep or stop.is_set():
                            continue
                        with contextlib.suppress(Exception), self.exclusive(state["scope"]) as path:
                            if json.loads(path.read_bytes()) == state:
                                with tempfile.TemporaryDirectory(prefix="job-", dir=root) as folder:
                                    self.forget(Path(folder), state, stop.is_set)
                                path.unlink()
            except Exception:
                pass
            stop.wait(60)

    def execute(self, task, messages, cancelled, *, model, effort, history, progress, usage, job, verify, check, poll_question=None):
        model, effort = resolve_options(self.catalog, model, effort)
        if job.get("options") and any(job["options"].get(k) not in (None, v)
                                      for k, v in (("tools", "auto"), ("budget", "auto"))):
            raise TaskError("旧页面的工具设置与原生模式不兼容，请刷新页面后重新发送。")
        try:
            with self.exclusive(job["native_scope"]) as path:
                args = cancelled, model, effort, history, progress, usage, job, verify, check, poll_question
                try:
                    return self._execute(path, task, messages, *args)
                except MissingCut:
                    point = job.get("branch") or {}
                    if not self.local or not point.get("verified_prefix"):
                        raise
                    # No turn/start has been sent. Re-read only the branch's
                    # own authorized prefix. Never resume or delete its source.
                    cold = [dict(m, files=[]) for m in messages]
                    return self._execute(path, task, cold, *args, web_branch=True)
                except MissingThread:
                    if job.get("branch"):
                        raise TaskError("未找到官方分支会话，无法继续。原聊天和网站记录已保留。") from None
                    # Only a confirmed missing rollout, before turn/start.
                    # Re-fetch the authoritative history under the same lease.
                    old = json.loads(path.read_bytes())
                    self.forget(task, old, cancelled, keep_workspace=self.local)
                    path.unlink()
                    cold = [dict(m, files=[]) for m in messages]
                    return self._execute(path, task, cold, *args, recovered=old)
        except (KeyError, TypeError, ValueError, OSError, TimeoutError) as error:
            if cancelled():
                raise Cancelled from None
            if isinstance(error, TimeoutError):
                raise TaskError(UNRESPONSIVE) from None
            if isinstance(error, OSError):
                raise TaskError("本机文件或 Codex 连接异常，结果未确认。请先查看本轮记录，避免重复提交。") from None
            raise TaskError("本机会话或 Codex 回执校验未通过。请保留本轮记录并联系管理员核对。") from None

    def delivered(self, job, count):
        # Reconcile rejected individual attachments with the committed D1
        # receipt. Never update a binding already advanced by another job.
        with self.exclusive(job["native_scope"]) as path:
            if path.exists():
                state = json.loads(path.read_bytes())
                actual = job["native_files"] + count
                if state["job_id"] == job["id"] and state["files"] != actual:
                    save(path, dict(state, files=actual))

    def turn_rpc(self, task, cancelled, run, state):
        return self.rpc(task, cancelled, run)

    def branch_source(self, point, check):
        error = "找不到与原聊天一致的官方会话或附件，无法创建分支。原聊天已保留。"
        if not self.local or not self.source or point.get("missing"):
            raise TaskError(error)
        scope = point["scope"]
        source = self.thread_source(scope)
        path = self.states / (scope + ".json")
        if not path.exists():
            if point["position"] == 0 and point["status"] == "failed":
                # Submission failed before a first turn existed. No prefix to inherit.
                return None
            raise MissingCut(error)
        parent = json.loads(path.read_bytes())
        entry = {k: parent[k] for k in ("scope", "thread_id", "job_id", "files")}
        if (entry["scope"] != scope or entry["thread_id"] != point["thread_id"]
                or check(entry, workspace=True)["keep"] != [entry["job_id"]]):
            raise TaskError(error)
        if parent["job_id"] == point["prior"] and point["status"] == "failed" and parent["total"] > 0:
            # A failed upload or admission may never have started a native turn.
            point = dict(point, through_prior=True, turns=point["position"])
        elif parent["job_id"] != point["head"]:
            raise MissingCut(error)
        return dict(point, source=source), parent

    def _execute(self, path, task, messages, cancelled, model, effort, history, progress, usage, job, verify, check, poll_question, *, recovered=None, web_branch=False):
        root = Path(tempfile.mkdtemp(dir=task, prefix="work-"))
        previous = json.loads(path.read_bytes()) if path.exists() else None
        branch = self.branch_source(job["branch"], check) if job.get("branch") and not web_branch else None
        if web_branch and previous:
            raise ValueError
        # Creating a fork needs a verified official cut. An existing branch
        # already has its own account-scoped D1 transcript, like any other chat.
        if previous:
            if previous["thread_id"] != job["thread_id"] or previous["scope"] != job["native_scope"]:
                raise ValueError
            # Resume a stop only with matching website and signed server receipts.
            # Timeouts, killed processes and unacknowledged turns remain tombstones.
            interrupted = self.local and previous.get("interrupted") is True
            flags = {"stopped": True} if interrupted else {}
            matches = (job["native_prior"] == previous["job_id"] if "native_manifest" in job else
                       len(job["messages"]) >= 2 and job["messages"][-2]["id"] == previous["job_id"] + "-assistant")
            if (not matches
                    or previous["files"] != job["native_files"] - len(job["messages"][-1]["files"])
                    or (previous["total"] <= 0 and not interrupted)
                    or check({k: previous[k] for k in ("scope", "thread_id", "job_id", "files")}, **flags)["keep"]
                    != [previous["job_id"]]):
                # Independently verify the workspace against this owner's files.
                if self.local and previous.get("workspace") and previous["total"] == 0:
                    entry = {k: previous[k] for k in ("scope", "thread_id", "job_id", "files")}
                    if check(entry, workspace=True)["keep"] == [entry["job_id"]]:
                        recovered = previous
                try:
                    self.forget(task, previous, cancelled, keep_workspace=bool(recovered))
                except TurnMismatch:
                    # A later failed submission can leave the old binding
                    # behind. Never delete a rollout whose tail changed.
                    if not self.local or not (interrupted or previous["total"] == 0):
                        raise
                path.unlink()
                previous = None

        # Also provide a complete on-disk transcript after a stop. Never replay
        # old prompts as new turns, even if the rollout was lost.
        resumed = bool(branch or previous and not previous.get("interrupted"))
        source_files, sources, issues = {}, {}, []
        verified = {} if self.local else None
        owner = previous if self.local and previous and previous.get("workspace") else None
        prior_root = self.workspaces / job["native_scope"] / identifier(owner["workspace"]) if owner else None
        activity = getattr(progress, "activity", None)
        if activity:
            if web_branch:
                activity.note("原生分支点不可用，已按本分支的网站历史和附件新建会话。")
            elif branch:
                activity.note("正在从所选轮次建立分支，仅带入分支点前的历史和本轮附件。")
            elif not resumed and (len(job["messages"]) > 1 or job.get("next_cursor")):
                activity.note("停止后继续，已提供此前对话与附件索引。" if previous and previous.get("interrupted")
                              else "未能沿用原生会话，已提供可用的网站历史与附件索引，不会重放旧任务。")
        data = inputs(task, root, job, messages, history, resumed, cancelled, source_files=source_files,
                      prior=prior_root, cache=owner.get("verified") if owner else None, verified=verified)
        if activity:
            # Includes earlier pages resolved against this lease during inputs().
            activity.input_images.update((path, file_id) for path, file_id in source_files.items()
                                         if path.endswith((".jpg", ".jpeg", ".png", ".webp", ".svg")))
            activity.lease.event("materials-ready")
        if self.local:
            if job.get("project_instructions"):
                data.append({"type": "text", "text_elements": [], "text":
                             "\n\n本轮所属项目的说明（教师提供）\n" + job["project_instructions"]})
        state = dict(scope=job["native_scope"], thread_id=identifier(job["thread_id"]),
                     job_id=identifier(job["id"]), files=job["native_files"], total=0)
        if verified:
            state["verified"] = verified
        if branch:
            state["forked_from"] = identifier(branch[1]["codex"])
        elif previous and previous.get("forked_from"):
            state["forked_from"] = identifier(previous["forked_from"])
        directory = self.workspaces / state["scope"]
        directory.mkdir(exist_ok=True, mode=0o700)
        saved = directory / state["job_id"]
        prior = directory / identifier(previous["job_id"]) if previous else None
        if self.local:
            # Reuse the original path (including pre-upgrade snapshots). A
            # venv, npm links and Chrome profiles cannot be copied or relocated.
            owner = previous or recovered or state
            state["workspace"] = identifier(owner.get("workspace", owner["job_id"]))
            saved = directory / state["workspace"]
            if not stat.S_ISDIR(safe_info(directory).st_mode):
                raise ValueError
            saved.mkdir(exist_ok=True, mode=0o700)
            if not stat.S_ISDIR(safe_info(saved).st_mode):
                raise ValueError
            # Replace only the website's versioned inputs, freshly verified
            # against this lease. Never treat working files as attachments.
            incoming = saved / "in"
            if incoming.exists():
                if not stat.S_ISDIR(safe_info(incoming).st_mode):
                    raise ValueError
                shutil.rmtree(incoming)
            shutil.move(root / "in", incoming)
            root = saved
            (root / "browser-preview.png").unlink(missing_ok=True)
            baseline = set()
            images = root / "images"
            if images.exists() and stat.S_ISDIR(safe_info(images).st_mode):
                baseline = {f.relative_to(root) for f in images.iterdir()}
        else:
            baseline = restore(prior, root, cancelled) if prior else set()
        before = candidates(root) if self.local else None
        for item in data:
            if item["type"] == "localImage":
                item["path"] = str(root / item["path"])
        state["agents"] = dict(previous.get("agents", {})) if previous else {}
        if progress:
            progress("", "正在处理")

        def run(rpc):
            self.authenticate(rpc)
            rpc.poll_question = poll_question
            self.register(rpc, root)
            source = {"source": self.thread_source(state["scope"])} if self.source else {}
            continuing = previous
            try:
                tid, env = rpc.open(connection, root, self.server_home, self.provider, model, effort, previous,
                                    **({"branch": branch} if branch else {}), **source)
            except TurnMismatch as exc:
                if branch:
                    raise MissingCut(str(exc)) from None
                if not (self.local and previous and previous.get("interrupted")):
                    raise
                # The verified stop already supplied the entire website index.
                # Preserve this chat's workspace but never use the changed rollout.
                if activity:
                    activity.note("停止回执与原生末轮不一致，已按本聊天的历史和附件新建会话。")
                continuing = None
                state.pop("forked_from", None)
                state["agents"] = {}
                tid, env = rpc.open(connection, root, self.server_home, self.provider, model, effort, None, **source)
            self.guard(rpc, tid)
            state["codex"] = tid
            # A crash must leave a recoverable tombstone, never a resumable
            # pointer to an unconfirmed paid turn.
            verify()
            def checkpoint():
                if self.source and rpc.turn:
                    state["turn"] = identifier(rpc.turn[1])
                    if rpc.interrupted:
                        state["interrupted"] = True
                save(path, state)

            checkpoint()
            with self.image_scope(tid, child):
                initial = continuing["total"] if continuing else 0
                if continuing and continuing.get("interrupted") or branch and branch[0]["position"]:
                    initial = None
                if activity:
                    activity.lease.event("turn-start")
                result = rpc.run(tid, env, data, model, effort, initial,
                                 usage, progress, self.recorder(job), state["agents"], checkpoint)
                issues.extend(rpc.delivery_issues)
                return result

        with self.environment(root) as (child, connection):
            text, images, total = self.turn_rpc(task, cancelled, run, state)
        # The lease owns the workspace until all selected files are copied.
        # Both projections are public. Remove exact host credentials before
        # deriving either one, even when they occur inside an invalid link.
        for secret in getattr(activity, "secrets", ()):
            text = text.replace(secret, "〔凭据已隐藏〕")
        original = public_text(text, root)
        text, generated = store_images(root, text, images, issues=issues)
        text, paths = collect(root, text, generated, cancelled=cancelled, destination=task / "out",
                              baseline=baseline, before=before, issues=issues,
                              questions=bool(progress and getattr(progress, "activity", None) and
                                             progress.activity.has_questions),
                              source_files=source_files, sources=sources)
        if not self.local:
            save_workspace(root, saved, cancelled)
        verify()
        save(path, dict(state, total=total, files=state["files"] + len(paths)))
        prune(directory, keep=saved)
        reply = {"content": public_text(text, root), "files": [p.name for p in paths]}
        if self.local:
            if original != reply["content"]:
                reply["original"] = original
            reply.update(sources=sources, issues=issues)
        return reply
