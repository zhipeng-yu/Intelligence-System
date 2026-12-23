"""Read the managed Codex model catalog over a short-lived stdio connection."""
from __future__ import annotations

import json
import re
import subprocess
import threading
import time


MODEL_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}")
EFFORT_ID = re.compile(r"[a-z][a-z0-9_-]{0,31}")
_FIELDS = {"id", "name", "efforts", "default_effort", "is_default"}
_MAX_MODELS = 128
_MAX_LINE = 2 * 1024 * 1024


def validate_catalog(entries):
    """Validate a whole normalized snapshot, including cached snapshots."""
    if not isinstance(entries, list) or not 1 <= len(entries) <= _MAX_MODELS:
        raise ValueError
    ids = set()
    for item in entries:
        if not isinstance(item, dict) or item.keys() != _FIELDS:
            raise ValueError
        model, name, efforts = item["id"], item["name"], item["efforts"]
        if (not isinstance(model, str) or not MODEL_ID.fullmatch(model)
                or model == "default" or model in ids
                or not isinstance(name, str) or not 1 <= len(name) <= 100
                or name != name.strip() or not name.isprintable()
                or type(item["is_default"]) is not bool
                or not isinstance(efforts, list) or len(efforts) > 16
                or any(not isinstance(e, str) or not EFFORT_ID.fullmatch(e) or e == "default" for e in efforts)
                or len(efforts) != len(set(efforts))
                or item["default_effort"] not in (efforts or ["default"])):
            raise ValueError
        ids.add(model)
    if sum(item["is_default"] for item in entries) != 1:
        raise ValueError
    return entries


def _exchange(child):
    remaining = 8 * 1024 * 1024

    def send(message):
        child.stdin.write(json.dumps(message).encode("ascii") + b"\n")
        child.stdin.flush()

    def request(number, method, params):
        nonlocal remaining
        send({"id": number, "method": method, "params": params})
        while True:
            line = child.stdout.readline(_MAX_LINE + 1)
            remaining -= len(line)
            if remaining < 0 or len(line) > _MAX_LINE or not line.endswith(b"\n"):
                raise ValueError
            # Notifications and diagnostic output do not belong to this response.
            if not line.lstrip().startswith(b"{"):
                continue
            response = json.loads(line.decode("utf-8"))
            if ("method" in response or type(response.get("id")) is not int
                    or response["id"] != number):
                continue
            if "error" in response or not isinstance(response.get("result"), dict):
                raise ValueError
            return response["result"]

    request(1, "initialize", {"clientInfo": {"name": "ledu_workbench", "version": "1.0.0"}})
    send({"method": "initialized"})
    params = {"includeHidden": False, "limit": 32}
    entries = []
    seen = set()
    for number in range(2, _MAX_MODELS + 2):
        page = request(number, "model/list", params)
        rows = page.get("data")
        if not isinstance(rows, list) or len(rows) > _MAX_MODELS:
            raise ValueError
        for row in rows:
            if not isinstance(row, dict) or type(row.get("hidden")) is not bool:
                raise ValueError
            if row["hidden"]:
                continue
            choices = row["supportedReasoningEfforts"]
            preferred = row["defaultReasoningEffort"]
            if (not isinstance(choices, list) or len(choices) > 16
                    or not isinstance(preferred, str) or not EFFORT_ID.fullmatch(preferred)):
                raise ValueError
            # 'model' is the CLI selector. The protocol's 'id' may be a UI alias.
            entries.append({
                "id": row["model"], "name": row["displayName"],
                "efforts": [choice["reasoningEffort"] for choice in choices],
                "default_effort": preferred if choices else "default",
                "is_default": row["isDefault"],
            })
        if len(entries) > _MAX_MODELS:
            raise ValueError
        cursor = page["nextCursor"]
        if cursor is None:
            # The provider's preferred model might be hidden.
            if entries and all(item["is_default"] is False for item in entries):
                entries[0]["is_default"] = True
            return validate_catalog(entries)
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 1024 or cursor in seen:
            raise ValueError
        seen.add(cursor)
        params["cursor"] = cursor
    raise ValueError


def exchange(command, cwd, env, cancelled, timeout, handler, *, contain=None):
    """Bound short calls by time and native turns by their live lease and transport."""
    deadline = time.monotonic() + timeout if timeout is not None else None
    if (timeout is not None and timeout <= 0) or cancelled():
        raise TimeoutError
    try:
        with subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as child:
            result = None

            def read_server():
                nonlocal result
                try:
                    result = handler(child)
                except (KeyError, TypeError, ValueError, OSError, RecursionError, AttributeError):
                    pass

            # Pipe reads can block on a partial line. Keep the deadline and
            # cancellation checks independent of the server's response.
            reader = threading.Thread(target=read_server, daemon=True)
            job = None
            try:
                if contain is not None:
                    job = contain(child)
                reader.start()
                while reader.is_alive():
                    left = deadline - time.monotonic() if deadline is not None else 0.1
                    if left <= 0 or cancelled():
                        raise TimeoutError
                    reader.join(min(left, 0.1))
                if cancelled() or (deadline is not None and time.monotonic() >= deadline):
                    raise TimeoutError
                if result is None:
                    raise ValueError
                child.stdin.close()
                try:
                    child.wait(timeout=0.25)
                except subprocess.TimeoutExpired:
                    pass
                return result
            finally:
                if job is not None:
                    job.Close()
                if child.poll() is None:
                    child.kill()
                child.wait()
                if reader.is_alive():
                    reader.join()
    except TimeoutError:
        raise
    except (OSError, ValueError, subprocess.SubprocessError):
        raise ValueError("Codex unavailable") from None


def discover(command, cwd, env, cancelled, timeout=25, *, contain=None):
    """Return only complete catalogs. Never forward server output or error details."""
    return exchange(command, cwd, env, cancelled, timeout, _exchange, contain=contain)
