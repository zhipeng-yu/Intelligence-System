"""Ephemeral Codex app-server turns for the Ledu production workbench."""
from __future__ import annotations

import json
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit
import urllib.request

from .workbench_execution import (
    INPUT_ERROR, OUTPUT_ERROR, TIMEOUT, Cancelled, ExecutorOffline, TaskError,
    clean_environment, communicate, contain_windows_process, helper, resolve_options,
)
from .workbench_models import discover, exchange
from .workbench_tools import GUIDANCE, Tools


ORIGIN = "https://ledu-school-archive.pages.dev"
MATERIALS = Path(__file__).with_name("workbench_materials.py").resolve()
CAPACITY_ERROR = "这次需要阅读的内容超过单次处理容量，请拆分材料或在新聊天中发送。"
MODEL_ERROR = "本次未收到完整回复，请稍后重试，或选择其他可用的模型和推理强度。"


def desktop_key():
    """Only the local worker decrypts its dedicated site credential."""
    import win32crypt
    path = Path(os.environ["LOCALAPPDATA"]) / "LeduWorkbench" / "worker.dpapi"
    if not path.is_file() or path.resolve() != path or path.stat().st_size > 4096:
        raise ValueError
    return win32crypt.CryptUnprotectData(path.read_bytes(), ORIGIN.encode(), None, None, 1)[1].decode("ascii")


def installed_cli():
    """Resolve the registered OpenAI package independently of shell PATH and the current checkout."""
    system = Path(os.environ["SystemRoot"]) / "System32"
    script = (
        "$pkg=Get-AppxPackage -Name OpenAI.Codex | Where-Object "
        "{$_.PackageFamilyName -eq 'OpenAI.Codex_2p2nqsd0c76g0'} | Select-Object -First 1; "
        "if ($pkg) { [Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "[Console]::Write($pkg.InstallLocation) }"
    )
    location = subprocess.check_output(
        [system / "WindowsPowerShell/v1.0/powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        cwd=system, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW, timeout=15,
    ).decode("utf-8-sig")
    cli = Path(location) / "app/resources/codex.exe"
    if (not cli.is_absolute() or not cli.is_file() or cli.resolve() != cli
            or not re.fullmatch(r"OpenAI\.Codex_[\d.]+_\w+__2p2nqsd0c76g0", Path(location).name)):
        raise ValueError
    return cli


def cli_environment(cwd):
    # The signed client handles login. Never open session files or forward the
    # website key, a desktop control socket, API keys or parent turn identity.
    env = clean_environment(cwd)
    env["CODEX_HOME"] = str(Path.home() / ".codex")
    env["PATH"] = str(Path(env["SystemRoot"]) / "System32")
    proxy = urllib.request.getproxies_registry().get("https", "")
    if proxy:
        parsed = urlsplit(proxy)
        if (parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "::1", "localhost")
                and parsed.port and parsed.username is None and parsed.path in ("", "/")
                and not parsed.query and not parsed.fragment):
            env["HTTPS_PROXY"] = proxy
    return env


def material(root, action, cancelled, **fields):
    data = json.dumps({"action": action, **fields}, ensure_ascii=False).encode("utf-8")
    raw = communicate(root, [sys.executable, "-I", "-B", "-X", "utf8", str(MATERIALS)],
                      clean_environment(root), data, cancelled, 240,
                      OUTPUT_ERROR if action == "render" else INPUT_ERROR,
                      max_bytes=32 * 1024 * 1024, capacity_error=CAPACITY_ERROR)
    return json.loads(raw)


def conversation(child, cwd, model, effort, instructions, payload, cancelled, tools=None):
    """Verify the host's isolation response before writing any task content to stdin."""
    remaining = 512 * 1024 * 1024
    pending = deque()
    seen = set()

    def send(message):
        if cancelled():
            raise ValueError
        child.stdin.write(json.dumps(message, ensure_ascii=False).encode("utf-8") + b"\n")
        child.stdin.flush()

    def read():
        nonlocal remaining
        line = child.stdout.readline(min(remaining, 36 * 1024 * 1024))
        remaining -= len(line)
        if not line.endswith(b"\n"):
            raise ValueError
        event = json.loads(line)
        if ("id" in event and "method" in event and
                (tools is None or event["method"] != "item/tool/call")) or event.get("method") == "model/rerouted":
            # Only the bounded tools registered for this job. No command,
            # filesystem, approval, authentication or plugin requests.
            raise ValueError
        return event

    def call(number, method, params):
        send({"id": number, "method": method, "params": params})
        while True:
            event = read()
            if event.get("method") == "item/tool/call":
                if method != "turn/start":
                    raise ValueError
                pending.append(event)
                continue
            if event.get("id") == number:
                if "error" in event:
                    raise ValueError
                return event["result"]
            if method == "turn/start" and event.get("method") in ("item/started", "item/completed", "turn/completed"):
                pending.append(event)

    call(1, "initialize", {"clientInfo": {"name": "ledu_workbench", "version": "1.0.0"},
                           "capabilities": {"experimentalApi": True}})
    send({"method": "initialized"})
    # The authentication method alone is relevant. Do not retain identity data.
    if (call(2, "account/read", {"refreshToken": False})["account"] or {}).get("type") != "chatgpt":
        return {"offline": True}
    if payload is None:
        # The offline model catalog and cached login can both be stale. Check
        # provider availability before first heartbeat and on each refresh.
        limits = call(5, "account/rateLimits/read", {})["rateLimits"]
        if limits.get("rateLimitReachedType") or limits.get("spendControlReached") is True:
            return {"offline": True}
    params = {
        "isolatedDynamicTools": True, "ephemeral": True, "dynamicTools": tools.specs if tools else [], "environments": [],
        "allowProviderModelFallback": False, "model": model, "modelProvider": "openai",
        "approvalPolicy": "never", "sandbox": "read-only", "cwd": str(cwd),
        "baseInstructions": GUIDANCE if tools else "你是 Codex，独立分析分配的问题。只返回准确结论、关键证据与必要说明。没有外部工具，请勿虚构行动。",
        "developerInstructions": instructions,
    }
    if effort != "default":
        params["config"] = {"model_reasoning_effort": effort}
    response = call(3, "thread/start", params)
    thread = response["thread"]
    if (response.get("isolatedDynamicTools") is not True or response.get("instructionSources") != []
            or thread.get("ephemeral") is not True or thread.get("environments") != []
            or thread.get("path") is not None or thread.get("turns") != []
            or response.get("approvalPolicy") != "never" or response["sandbox"]["type"] != "readOnly"
            or response["modelProvider"] != "openai"):
        return {"offline": True}
    if (model and response["model"] != model) or (effort != "default" and response.get("reasoningEffort") != effort):
        raise ValueError
    if payload is None:
        return {"ready": True, "model": response["model"], "effort": response.get("reasoningEffort")}
    data = [{"type": "text", "text": json.dumps(payload["messages"], ensure_ascii=False)}]
    for url in payload["images"]:
        if not url.startswith(("data:image/png;base64,", "data:image/jpeg;base64,", "data:image/webp;base64,")):
            raise ValueError
        data.append({"type": "image", "url": url})
    turn = {"threadId": thread["id"], "model": model, "input": data, "environments": []}
    if effort != "default":
        turn["effort"] = effort
    turn_id = call(4, "turn/start", turn)["turn"]["id"]
    final = None
    while True:
        event = pending.popleft() if pending else read()
        method, x = event.get("method"), event.get("params", {})
        if method == "item/tool/call":
            if (tools is None or x["threadId"] != thread["id"] or x["turnId"] != turn_id
                    or x.get("namespace") is not None or x["tool"] not in tools.names
                    or not isinstance(x["callId"], str) or not x["callId"] or x["callId"] in seen):
                raise ValueError
            seen.add(x["callId"])
            send({"id": event["id"], "result": tools.dispatch(x["tool"], x["arguments"])})
        elif method in ("item/started", "item/completed"):
            if (x["threadId"] != thread["id"] or x["turnId"] != turn_id
                    or x["item"]["type"] not in ("agentMessage", "userMessage", "reasoning", "contextCompaction",
                                                 "dynamicToolCall", "plan")):
                raise ValueError
            item = x["item"]
            if item["type"] == "dynamicToolCall" and (not tools or item["tool"] not in tools.names):
                raise ValueError
            if (method == "item/completed" and item["type"] == "agentMessage"
                    and item.get("phase") in ("final_answer", None)):
                if final is not None or len(item["text"].encode("utf-8")) > 2 * 1024 * 1024:
                    raise ValueError
                final = item["text"]
        if method == "turn/completed":
            if x["threadId"] != thread["id"] or x["turn"]["id"] != turn_id:
                raise ValueError
            info = (x["turn"].get("error") or {}).get("codexErrorInfo")
            if (info in ("unauthorized", "usageLimitExceeded") or
                    isinstance(info, dict) and any(isinstance(v, dict) and v.get("httpStatusCode") == 401
                                                   for v in info.values())):
                return {"offline": True}
            if info == "contextWindowExceeded":
                return {"capacity": True}
            if x["turn"]["status"] != "completed" or not final:
                raise ValueError
            return {"reply": tools.result(final) if tools else {"content": final, "files": []}}


class Desktop:
    demo = False
    uses_history = True

    def __init__(self):
        self.cli = installed_cli()
        self.catalog = []

    def available(self):
        return self.cli.is_file() and MATERIALS.is_file()

    def command(self, cwd):
        settings = ('history.persistence="none"', 'analytics.enabled=false', 'web_search="disabled"',
                    'features.hooks=false', 'features.memories=false', 'model_provider="openai"')
        return [str(self.cli), *(part for opt in settings for part in ("-c", opt)),
                "app-server", "--stdio", "--log-dir", str(cwd)]

    def ready(self, root):
        return (self.available() and helper(root, {"action": "check"}, lambda: False).get("ok") is True
                and material(root, "check", lambda: False).get("ok") is True)

    def invoke(self, cwd, model, effort, payload, cancelled, tools=None):
        from .workbench_materials import INSTRUCTIONS
        result = exchange(
            self.command(cwd), cwd, cli_environment(cwd), cancelled, 45 if payload is None else 28 * 60,
            lambda child: conversation(child, cwd, model, effort, INSTRUCTIONS, payload, cancelled, tools),
            contain=contain_windows_process,
        )
        if result.get("offline"):
            raise ExecutorOffline
        if result.get("capacity"):
            raise TaskError(CAPACITY_ERROR)
        return result

    def refresh_models(self, root, cancelled):
        with tempfile.TemporaryDirectory(prefix="job-", dir=root) as folder:
            cwd = Path(folder)
            rows = discover(self.command(cwd), cwd, cli_environment(cwd), cancelled, contain=contain_windows_process)
            # Public built-in catalogs can be returned while signed out. An
            # empty thread verifies both login and policy without a paid turn.
            defaults = self.invoke(cwd, None, "default", None, cancelled)
            if defaults.get("ready") is not True:
                raise ExecutorOffline
            preferred = next((r for r in rows if r["id"] == defaults["model"]), None)
            if preferred:
                for row in rows:
                    row["is_default"] = row is preferred
                if defaults["effort"] in preferred["efforts"]:
                    preferred["default_effort"] = defaults["effort"]
            self.catalog = rows

    def execute(self, root, messages, cancelled, *, model="default", effort="default", history=None):
        if not self.available():
            raise ExecutorOffline
        model, effort = resolve_options(self.catalog, model, effort)
        paths = [f["path"] for msg in messages for f in msg["files"]]
        if paths:
            helper(root, {"action": "inspect", "paths": paths}, cancelled)
        try:
            data = material(root, "extract", cancelled, messages=messages)
            for event, original in zip(data["messages"], messages):
                for attachment, source in zip(event["files"], original["files"]):
                    attachment["path"] = source["path"]
        except TaskError as error:
            if str(error) != CAPACITY_ERROR:
                raise
            # Keep the entire current request. Retrieve large inputs by path
            # and older text through the live, lease-bound history API.
            data = {"images": [], "messages": []}
            for msg in messages[-5:]:
                data["messages"].append({**msg, "content": msg["content"] if msg is messages[-1]
                                         else msg["content"][:6000], "partial_context": True})
            data["messages"][-1]["note"] = "材料较长，已保留本轮原文。请用 read_file、history 和 python 分批检查相关材料。"

        def review(task):
            with tempfile.TemporaryDirectory(prefix="job-", dir=root.parent) as folder:
                request = {"images": [], "messages": [{"role": "user", "content": task}]}
                return self.invoke(Path(folder), model, effort, request, cancelled)["reply"]["content"]

        def consult(tasks):
            with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
                return list(pool.map(review, tasks))

        native = None
        from . import workbench_native
        if workbench_native.available():
            def native(kind, prompt, images):
                return workbench_native.run(root, model, effort, kind, prompt, images, cancelled)

        tools = Tools(root, cancelled, history=history, consult=consult, native=native)
        try:
            with tempfile.TemporaryDirectory(prefix="job-", dir=root.parent) as folder:
                result = self.invoke(Path(folder), model, effort, data, cancelled, tools)
        except (ValueError, TimeoutError) as error:
            if cancelled():
                raise Cancelled from None
            raise TaskError(TIMEOUT if isinstance(error, TimeoutError) else MODEL_ERROR) from None
        return result["reply"]
