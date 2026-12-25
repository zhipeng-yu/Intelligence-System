"""Project public turn events without sharing RPC envelopes or reasoning text."""
from __future__ import annotations

import base64
import io
import json
import os
from pathlib import Path
import re
import threading
import time
import uuid

from .workbench_execution import TaskError
from .workbench_workspace import safe_info

STOPPED = "已按你的要求停止。已上报的用量会计入本周。"
TOOLS = {"commandExecution": "执行命令", "fileChange": "更改文件", "webSearch": "网络搜索",
         "imageView": "查看图片", "imageGeneration": "生成图片", "contextCompaction": "压缩上下文",
         "mcpToolCall": "MCP", "dynamicToolCall": "工具", "collabAgentToolCall": "并行协作",
         "sleep": "等待", "plan": "制定计划"}
SECRET = re.compile(r"(?i)https?://|[a-z]:[\\/]|\\\\|[a-z0-9_-]{24}|[\w.+-]+@|(?:password|api.?key|token|secret|bearer|cookie|authorization|密码|密钥|验证码|凭据)|\d{7}")

# Only display the public command and terminal text. Keep credentials out of
# the projection before any data crosses the worker boundary, including echoes.
SENSITIVE = re.compile(
    r"(?i)(?:(?:password|passwd|api[ _-]?key|token|secret|cookie|authorization|private.?key|"
    r"worker[_-]key|signature|\bsig|\bkey|密码|密钥|验证码|凭据)[\"']?\s*[:=]|"
    r"\bbearer\s+\S|https?://[^/\s]+@|\b(?:sk-|gh[pousr]_|github_pat_|AKIA|ASIA|xox[baprs]-)[\w-]{6,}|"
    r"\beyJ[\w-]+\.[\w-]+\.|(?:^|\s)(?:-u|--user|--password|--token|--api-key)\s+)")
KEY_BLOCK = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)", re.S)
ANSI = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\Z))")
REDACTED = "〔凭据已隐藏〕"
SHORTENED = "…〔记录过长，部分内容省略〕"


def public_terminal(value, root, secrets=(), partial=False):
    if not isinstance(value, str):
        return ""
    value = ANSI.sub("", value).replace("\x00", "�").replace("\r\n", "\n")
    value = KEY_BLOCK.sub(REDACTED, value)
    for secret in secrets:
        value = value.replace(secret, REDACTED)
        if partial:
            for n in range(min(len(value), len(secret) - 1), 0, -1):
                if value.endswith(secret[:n]):
                    value = value[:-n]
                    break
    if root:
        for prefix in (str(root), root.as_posix()):
            value = value.replace(prefix + "\\", "").replace(prefix + "/", "")
    value = re.sub(r"(?i)[a-z]:[\\/]users[\\/][^\\/\r\n]+[\\/]", "~/", value)
    return "\n".join(REDACTED if SENSITIVE.search(line) else line for line in value.split("\n"))


def clock_ms():
    return time.time_ns() // 1_000_000


def label(value, fallback, *, verbatim=False):
    if not isinstance(value, str) or SECRET.search(value):
        return fallback
    if verbatim:
        return value if value.strip() else fallback
    return " ".join(value.split())[:110] or fallback


def tool(item):
    kind = item["type"]
    name = TOOLS[kind]
    if kind == "commandExecution":
        # Only this short label is shared for child processes.
        cmd = item.get("command") or ""
        programs = [v for k, v in (("python", "Python"), ("node", "Node.js"), ("npm", "npm"),
                    ("cmd", "CMD"), ("pwsh|powershell", "PowerShell"), ("curl", "curl"),
                    ("playwright|chromium|puppeteer", "浏览器"))
                    if re.search(r"(?i)\b(?:" + k + r")\b", cmd)]
        if programs:
            name += " · " + " / ".join(programs)
        if type(item.get("exitCode")) is int:
            name += " · 退出码 " + str(item["exitCode"])
    elif kind == "fileChange":
        changes = item.get("changes") or []
        if changes:
            name += " · " + str(len(changes)) + " 项 · " + label(Path(changes[0]["path"]).name, "文件")
    elif kind in ("mcpToolCall", "dynamicToolCall", "collabAgentToolCall"):
        value = item.get("tool") or ""
        server = item.get("server") or ""
        if re.search("browser|playwright|cua_repl", server + value, re.I):
            name = "浏览器"
        if re.fullmatch(r"[\w.-]{1,100}", value):
            name += " · " + label(value, "工具调用")
    return name


class Activity:
    def __init__(self, site, lease, job=None):
        self.site, self.lease = site, lease
        self.lock = threading.Lock()
        self.steps, self.plan, self.agents = {}, [], {}
        self.rpc = self.root = self.stamp = self.frame = None
        self.sent, self.ack = set(), {}
        self.steer_times, self.answer_times = {}, {}
        self.stop_at = self.stop_nonce = None
        self.closed = threading.Event()
        self.wake = threading.Event()
        self.waiting = False
        self.last_delta = 0
        self.command_buffers = {}
        self.thinking = set()
        self.input_images = {}
        self.secrets = tuple(v for v in (getattr(site, "key", None), (job or {}).get("lease"))
                             if isinstance(v, str) and v)
        if job and job.get("messages"):
            # The leased page is chronological and ends at native_files. An
            # earlier, unloaded page contributes only its offset, never a URL.
            files = [f for message in job["messages"] for f in message["files"]]
            offset = job.get("native_files", len(files)) - len(files)
            for index, file in enumerate(files, offset + 1):
                if file["mime"].startswith("image/"):
                    ext = file["name"].rsplit(".", 1)[-1].lower()
                    self.input_images[f"in/{index:06d}.{ext}"] = file["id"]

    def image_id(self, path):
        if not self.root or not isinstance(path, str):
            return None
        relative = Path(os.path.abspath(self.root / path))
        if relative.is_relative_to(self.root):
            return self.input_images.get(relative.relative_to(self.root).as_posix().lower())

    def command_event(self, item, row, previous):
        key = item["id"]
        command = public_terminal(item.get("command"), self.root, self.secrets) or previous.get("command")
        if command:
            row["command"] = command
        if row["state"] == "inProgress":
            self.command_buffers.setdefault(key, "")
        else:
            streamed = self.command_buffers.pop(key, "")
            output = item.get("aggregatedOutput") or streamed
            if streamed is None and not output:
                row["output"] = previous.get("output", SHORTENED)
            elif output or isinstance(item.get("aggregatedOutput"), str):
                row["output"] = public_terminal(output, self.root, self.secrets)
        for field in ("exitCode", "durationMs"):
            if type(item.get(field)) is int:
                row[field] = item[field]

    def output_delta(self, data):
        key, delta = data["itemId"], data.get("delta")
        with self.lock:
            buffer = self.command_buffers.get(key)
            row = self.steps.get((0, key))
            if buffer is None or not row or not isinstance(delta, str):
                return
            # Accumulate before redacting. Only publish complete lines while a
            # command is running, so a packet boundary cannot reveal a secret.
            buffer += delta
            clipped = len(buffer) > 48000
            self.command_buffers[key] = None if clipped else buffer
            if not clipped and "\n" not in delta:
                return
            complete = buffer[:48000].rpartition("\n")[0].removesuffix("\r")
            row["output"] = public_terminal(complete, self.root, self.secrets)
            if clipped:
                row["output"] += SHORTENED
            self.last_delta = time.monotonic()
        self.notify()

    def answered(self, query, answers, at):
        with self.lock:
            self.answer_times[query["question_id"]] = at
            for index, (question, answer) in enumerate(zip(query["questions"], answers)):
                self.steps["answer", query["question_id"], index] = dict(
                    agent=0, kind="answer", state="completed", at=clock_ms(),
                    title=answer, quote=question["title"])
        self.notify()

    def notify(self):
        if self.lease.progress:
            self.lease.progress.changed.set()

    def event(self, method, data, child=None):
        with self.lock:
            agent = 0
            if child:
                agent = self.agents.setdefault(child, dict(agent=len(self.agents)+1, title="并行子任务",
                                                          state="inProgress"))["agent"]
                if method == "turn/completed":
                    self.agents[child]["state"] = data["turn"]["status"]
                    for row in (*self.steps.values(), *self.plan):
                        if row["agent"] == agent and row["state"] == "inProgress":
                            row["state"] = "unreported"
                elif method == "turn/started":
                    self.agents[child]["state"] = "inProgress"
                elif method == "usage":
                    self.agents[child]["title"] = f"并行子任务 · {data} Token"
            if method == "commentary" and not child:
                key = 0, data["id"]
                if data.get("partial"):
                    self.last_delta = time.monotonic()
                title = public_terminal(data["text"], self.root, self.secrets, data.get("partial", False))
                if title:
                    at = self.steps.get(key, {}).get("at", clock_ms())
                    self.steps[key] = dict(agent=0, title=title, state="update", kind="commentary", at=at)
                elif not data.get("partial"):
                    self.steps.pop(key, None)
            elif method == "turn/plan/updated":
                # Each thread replaces only its own plan, even if two steps
                # have the same wording. Never use a child message as a step.
                self.plan = [p for p in self.plan if p["agent"] != agent]
                self.plan.extend(dict(agent=agent, title=label(p["step"], "计划步骤", verbatim=True), state=p["status"])
                                 for p in data["plan"][:48])
                explanation = label(data.get("explanation"), "", verbatim=True)
                if explanation and not child:
                    self.steps["explanation"] = dict(agent=0, title=explanation, state="update", kind="commentary")
            elif method in ("item/started", "item/completed"):
                item = data["item"]
                if item["type"] == "reasoning" and not child:
                    if method == "item/started":
                        self.thinking.add(item["id"])
                    else:
                        self.thinking.discard(item["id"])
                    self.notify()
                    return
                if item["type"] not in TOOLS:
                    return
                status = "inProgress" if method == "item/started" else item.get("status", "completed")
                if item.get("exitCode") or item.get("success") is False:
                    status = "failed"
                key = agent, item["id"]
                row = dict(agent=agent, title=tool(item), state=status)
                if not child:
                    previous = self.steps.get(key, {})
                    row.update(kind=item["type"], at=previous.get("at", clock_ms()))
                    if self.root and item["type"] == "commandExecution":
                        self.command_event(item, row, previous)
                    if item["type"] == "imageView":
                        file_id = self.image_id(item.get("path")) or previous.get("fileId")
                        if file_id:
                            row["fileId"] = file_id
                self.steps[key] = row
            elif not child:
                return
            while len(self.steps) > 64:
                del self.steps[next(iter(self.steps))]
        self.notify()

    def delivery(self, title, state):
        with self.lock:
            self.steps["files"] = dict(agent=0, title=title, state=state, kind="delivery")
        self.notify()

    def snapshot(self, final=False):
        with self.lock:
            result = dict(steps=[dict(row) for row in list(self.steps.values())[-64:]], plan=sorted(self.plan, key=lambda p: p["agent"])[:48],
                          agents=list(self.agents.values())[-64:])
            if self.thinking and not final:
                result["thinking"] = True
            if final:
                for key in result:
                    result[key] = [dict(s, state="unreported") if s["state"] == "inProgress" else s for s in result[key]]
        # The existing activity field is measured in UTF-16 units. Reduce
        # terminal detail first, retaining public messages and truthful labels.
        for limit in (None, 32000, 16000, 8192, 4096, 1024, 160, 0):
            if limit is not None:
                for row in result["steps"]:
                    for field in ("output", "command"):
                        if len(row.get(field, "")) > limit:
                            row[field] = row[field][:limit] + SHORTENED
            encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            if len(encoded.encode("utf-16-le")) <= 96000:
                return encoded
        for key in ("steps", "plan"):
            result[key] = [dict(s) for s in result[key]]
            for row in result[key]:
                for field in ("title", "quote"):
                    if len(row.get(field, "")) > 110:
                        row[field] = row[field][:110] + SHORTENED
        encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        while len(encoded.encode("utf-16-le")) > 96000:
            for key in ("steps", "plan", "agents"):
                if result[key]:
                    result[key].pop(0)
                    break
            encoded = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        return encoded

    def receipts(self):
        with self.lock:
            return [dict(nonce=k, outcome=v, **({"sent_at": self.steer_times[k]}
                    if v == "accepted" and k in self.steer_times else {})) for k, v in self.ack.items()]

    def answer_receipts(self):
        with self.lock:
            return [dict(question_id=k, sent_at=v) for k, v in self.answer_times.items()]

    def bind(self, rpc, cwd):
        self.root = Path(cwd)
        self.rpc = rpc
        if self.waiting:
            self.wake.set()

    def capture(self):
        # Only a deliberately published task screenshot. Never capture the
        # Windows desktop or inspect another browser's tabs or user profile.
        if not self.root:
            return
        path = self.root / "browser-preview.png"
        try:
            info = safe_info(path)
            if info.st_mtime_ns == self.stamp:
                return
            from PIL import Image
            with Image.open(path, formats=["PNG"]) as picture:
                picture.thumbnail((640, 400))
                out = io.BytesIO()
                picture.convert("RGB").save(out, "JPEG", quality=68)
            if out.tell() <= 105000:
                self.frame = base64.b64encode(out.getvalue()).decode("ascii")
                self.stamp = info.st_mtime_ns
                self.notify()
        except FileNotFoundError:
            if self.frame:
                self.frame = self.stamp = None
                self.notify()
        except (OSError, ValueError, SyntaxError):
            pass

    def dispatch(self, command):
        nonce = str(uuid.UUID(command["nonce"]))
        if nonce in self.sent or self.closed.is_set() or self.lease.cancelled():
            return
        stop = command["kind"] == "stop"
        if stop and not self.stop_at:
            self.stop_nonce = nonce
            self.stop_at = time.monotonic()
        self.waiting = True
        rpc = self.rpc
        if not rpc:
            return
        self.waiting = False
        if not rpc.active or rpc.finished.is_set() or (rpc.final_received and not stop):
            return
        tid, turn = rpc.turn
        method = "turn/interrupt" if stop else "turn/steer"
        params = (dict(threadId=tid, turnId=turn) if stop else dict(threadId=tid, expectedTurnId=turn,
                  clientUserMessageId=nonce, input=[dict(type="text", text=command["message"], text_elements=[])]))
        self.sent.add(nonce)
        with self.lock:
            self.steps["signal", nonce] = dict(agent=0, title="", state="update", kind="signal",
                                               nonce=nonce, at=clock_ms())
        def record(at):
            with self.lock:
                self.steer_times[nonce] = at

        rpc.send(dict(id="live-" + nonce, method=method, params=params), on_sent=None if stop else record)
        self.notify()

    def received(self, event):
        nonce = event["id"][5:]
        if nonce in self.sent:
            # If interrupt failed, wait for an actual local stop or the final
            # receipt. A requested stop alone isn't proof of cancellation.
            if nonce == self.stop_nonce and "result" not in event:
                return
            with self.lock:
                self.ack[nonce] = "accepted" if "result" in event else "missed"
            self.wake.set()

    def stopped(self):
        with self.lock:
            self.ack[self.stop_nonce] = "accepted"
        return TaskError(STOPPED)

    def check(self):
        if self.stop_at:
            raise self.stopped()

    def poll(self):
        while not self.closed.is_set() and not self.lease.cancelled():
            self.wake.clear()
            try:
                try:
                    self.capture()
                except Exception:
                    pass  # a bad screenshot must never block the stop button
                ack = self.receipts()
                reply = self.site.post("signals", {**self.lease.ticket, "ack": ack})
                with self.lock:
                    for row in ack:
                        self.ack.pop(row["nonce"], None)
                if reply.get("command"):
                    self.dispatch(reply["command"])
            except Exception as exc:
                if getattr(exc, "status", None) in (401, 403, 409) and not self.closed.is_set():
                    self.lease.lost.set()
                    return
            self.wake.wait(.75)
