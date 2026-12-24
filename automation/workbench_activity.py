"""Public event projection. Never forward RPC parameters, output or reasoning."""
from __future__ import annotations

import base64
import io
import json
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


def label(value, fallback):
    if not isinstance(value, str) or SECRET.search(value):
        return fallback
    return " ".join(value.split())[:110] or fallback


def tool(item):
    kind = item["type"]
    name = TOOLS[kind]
    if kind == "commandExecution":
        # Classify the interpreter, never send a command line, URL or arguments.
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
    def __init__(self, site, lease):
        self.site, self.lease = site, lease
        self.lock = threading.Lock()
        self.steps, self.plan, self.agents = {}, [], {}
        self.rpc = self.root = self.stamp = self.frame = None
        self.sent, self.ack = set(), {}
        self.stop_at = self.stop_nonce = None
        self.closed = threading.Event()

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
                elif method == "turn/started":
                    self.agents[child]["state"] = "inProgress"
                elif method == "usage":
                    self.agents[child]["title"] = f"并行子任务 · {data} Token"
            if method == "commentary" and not child:
                title = label(data["text"], "")
                if title:
                    self.steps[0, data["id"]] = dict(agent=0, title=title, state="update")
            elif method == "turn/plan/updated" and not child:
                self.plan = [dict(agent=0, title=label(p["step"], "计划步骤"), state=p["status"])
                             for p in data["plan"][:48]]
            elif method in ("item/started", "item/completed"):
                item = data["item"]
                if item["type"] not in TOOLS:
                    return
                status = "inProgress" if method == "item/started" else item.get("status", "completed")
                if item.get("exitCode") or item.get("success") is False:
                    status = "failed"
                self.steps[agent, item["id"]] = dict(agent=agent, title=tool(item), state=status)
                while len(self.steps) > 64:
                    del self.steps[next(iter(self.steps))]
            elif not child:
                return
        self.notify()

    def delivery(self, title, state):
        with self.lock:
            self.steps["files"] = dict(agent=0, title=title, state=state)
        self.notify()

    def snapshot(self, final=False):
        with self.lock:
            result = dict(steps=list(self.steps.values()), plan=self.plan, agents=list(self.agents.values())[-64:])
            if final:
                for key in ("steps", "agents"):
                    result[key] = [dict(s, state="unreported") if s["state"] == "inProgress" else s for s in result[key]]
            return json.dumps(result, ensure_ascii=False, separators=(",", ":"))

    def receipts(self):
        with self.lock:
            return [dict(nonce=k, outcome=v) for k, v in self.ack.items()]

    def bind(self, rpc, cwd):
        self.root = Path(cwd)
        self.rpc = rpc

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
        rpc = self.rpc
        if nonce in self.sent or self.closed.is_set() or self.lease.cancelled():
            return
        stop = command["kind"] == "stop"
        if stop and not self.stop_at:
            self.stop_nonce = nonce
            self.stop_at = time.monotonic()
        if not rpc or not rpc.active or rpc.finished.is_set() or (rpc.final_received and not stop):
            return
        tid, turn = rpc.turn
        method = "turn/interrupt" if stop else "turn/steer"
        params = (dict(threadId=tid, turnId=turn) if stop else dict(threadId=tid, expectedTurnId=turn,
                  clientUserMessageId=nonce, input=[dict(type="text", text=command["message"], text_elements=[])]))
        self.sent.add(nonce)
        rpc.send(dict(id="live-" + nonce, method=method, params=params))

    def received(self, event):
        nonce = event["id"][5:]
        if nonce in self.sent:
            with self.lock:
                self.ack[nonce] = "accepted" if "result" in event else "missed"

    def check(self):
        if self.stop_at:
            with self.lock:
                self.ack[self.stop_nonce] = "accepted"
            raise TaskError(STOPPED)

    def poll(self):
        while not self.closed.is_set() and not self.lease.cancelled():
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
            self.closed.wait(.75)
