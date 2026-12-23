"""One-at-a-time teacher-side benchmark driver for the loopback preview only.

Use --fixture for canned responses. --paid requires separate authorization.
An existing request file permits lookup and downloads, never another POST.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import uuid

from .native_compare import fingerprint, tasks, tools
from .runner import attempt, local

MODEL, EFFORT = "gpt-6.2-sol", "medium"
CLOCK = "submit-api-download"


class Stop(Exception):
    """A short, public error. Never print any request, credentials or paths."""


def require(condition, message="本机验收回执与任务不符"):
    if not condition:
        raise Stop(message)


def uid(value):
    require(str(uuid.UUID(value)) == value)
    return value


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def events(root, request_id):
    path = local(local(root, "events"), uid(request_id) + ".jsonl")
    if not path.exists():
        return None
    require(path.stat().st_size <= 1024**2, "事件清单过大")
    with path.open(encoding="utf-8-sig") as stream:
        rows = [json.loads(line) for line in stream if line.strip()]
    require(all(isinstance(row, dict) and row.get("event") == "tool_done" for row in rows),
            "工具事件格式不符")
    # Carry only the comparison's allowlisted fields, never raw arguments.
    return [dict(event="tool_done", **item) for item in tools(rows)]


def save(path, value, *, first=False):
    data = (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode()
    # Reserve an ID before the first POST, including across simultaneous invocations.
    if first:
        with path.open("xb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    else:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        Path(stream.name).replace(path)


class Preview:
    def __init__(self, port, paid):
        require(1 <= port <= 65535, "本机端口无效")
        self.port = port
        self.source = "native" if paid else "fixture"
        self.mode = "native-paid" if paid else "native-fixture"
        self.generation = None

    @contextlib.contextmanager
    def request(self, path, body=None, mime="application/json", method=None):
        # No redirects, proxies, browser sessions, environment keys or remote hosts.
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=45)
        headers = {"Origin": f"http://127.0.0.1:{self.port}", "X-Workbench-User": "u0",
                   "X-Ledu-Test-Mode": self.mode, "Content-Type": mime}
        try:
            conn.request(method or ("GET" if body is None else "POST"), "/api/workbench/" + path,
                         body=body, headers=headers)
            with conn.getresponse() as response:
                require(response.getheader("X-Ledu-Test-Mode") == self.mode, "测试站模式不符")
                require(response.status in (200, 202), f"本机接口返回 HTTP {response.status}")
                generation = int(response.getheader("X-Ledu-Worker-Generation"))
                require(generation > 0 and self.generation in (None, generation), "处理器在本题中途重启")
                self.generation = generation
                yield response
        finally:
            conn.close()

    def json(self, path, *args):
        with self.request(path, *args) as response:
            return json.loads(response.read())

    def ready(self, after=0):
        deadline = time.monotonic() + 90
        while True:
            self.generation = None
            status = self.json("status")
            require(status["demo"] is True and status["user_id"] == "u0", "仅限本机合成账号")
            if status["online"] and self.generation > after:
                require(any(row["id"] == MODEL and EFFORT in row["efforts"] for row in status["catalog"]),
                        "目录缺少待测模型或档位")
                return
            require(time.monotonic() < deadline, "本机处理器尚未就绪或未按要求重启")
            time.sleep(.4)

    def upload(self, path):
        item = self.json("uploads", json.dumps(dict(name=path.name, size=path.stat().st_size)).encode())
        key, size = uid(item["id"]), item["part_size"]
        require(size == 8 * 1024**2)
        with path.open("rb") as stream:
            for n, chunk in enumerate(iter(lambda: stream.read(size), b""), 1):
                require(self.json(f"uploads/{key}?part={n}", chunk, "application/octet-stream", "PUT")["ok"])
        require(self.json("uploads/" + key, b"{}")["ok"])
        return key

    def submit(self, fields):
        boundary = uuid.uuid4().hex
        chunks = [f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'
                  for key, value in fields.items()]
        return self.json("messages", ("".join(chunks) + f"--{boundary}--\r\n").encode(),
                         "multipart/form-data; boundary=" + boundary)

    def download(self, item, destination=None):
        digest = hashlib.sha256()
        with self.request("files/" + uid(item["id"])) as response, contextlib.ExitStack() as stack:
            require(response.getheader("Content-Type") == item["mime"]
                    and int(response.getheader("Content-Length")) == item["size"])
            if destination:
                tmp = stack.enter_context(tempfile.NamedTemporaryFile(dir=destination.parent, delete=False))
            count = 0
            while chunk := response.read(1024**2):
                count += len(chunk)
                require(count <= item["size"])
                digest.update(chunk)
                if destination:
                    tmp.write(chunk)
            require(count == item["size"], "附件下载不完整")
        if destination:
            staged = Path(tmp.name)
            if destination.exists():
                staged.unlink()
            else:
                staged.replace(destination)
            require(sha(destination) == digest.hexdigest(), "已存在的文件内容不同")
        return digest.hexdigest()


def suite(root, ids, duel):
    rows = json.loads(local(root, "tasks.json").read_text("utf-8-sig"))
    manifest = {row["id"]: row for row in rows}
    require(len(rows) == len(manifest) and len(ids) == len(set(ids)), "题号重复")
    # Never follow an arbitrary path supplied by tasks.json. Regenerate the
    # approved cases from the pinned originals and compare all fields.
    cases = {t["id"]: t for t in tasks(duel if any(n < 5 for n in ids) else None)}
    selected = []
    for n in ids:
        require(n in cases and n in manifest, "题号不存在或未指定原题目录")
        t = cases[n]
        expected = dict(id=n, prompt=t["prompt"], files=t["files"], previous=t.get("previous"),
                        inputSha256=fingerprint(t))
        require(manifest[n] == expected, "题干、附件或前序与原始清单不符")
        selected.append(expected)
    return selected


def run_one(site, root, task, restarted=False):
    n, prev = task["id"], task["previous"]
    folder = local(root, str(n))
    state_path = local(root, f".request-{n}.json")
    done_path = local(folder, "done.json")
    done, _, outputs, valid = attempt(root, n)
    identity = dict(id=n, source=site.source, inputSha256=task["inputSha256"], previous=prev)
    if done["status"] != "missing":
        require(valid and all(done.get(k) == v for k, v in identity.items())
                and (done["model"], done["effort"]) == (MODEL, EFFORT)
                and all(sha(p) == f["sha256"] for p, f in zip(outputs, done["files"])), "既有记录校验失败")
        if state_path.exists() and done.get("events") is None:
            state = json.loads(state_path.read_text("utf8"))
            require(all(state.get(k) == v for k, v in identity.items()))
            done["events"] = events(root, state["request_id"])
            if done["events"] is not None:
                save(done_path, done)
        print(f"{n} 已有记录，跳过", flush=True)
        return done["status"]

    parent = None
    if prev:
        row, _, _, ok = attempt(root, prev)
        require(ok and row["status"] == "completed" and row["source"] == site.source, "前序任务未完成")
        parent = json.loads(local(root, f".request-{prev}.json").read_text("utf8"))
        require(parent["inputSha256"] == row["inputSha256"] and parent["source"] == site.source)
    thread = uid(parent["thread_id"]) if parent else None
    require(n != 71 or restarted, "第 71 题须单独确认已重启")
    site.ready(parent["generation"] if n == 71 else 0)
    resumed = state_path.exists()
    if resumed:
        state = json.loads(state_path.read_text("utf8"))
        require(all(state.get(k) == v for k, v in identity.items()), "已发任务的输入或来源不匹配")
        receipt = site.json("requests/" + uid(state["request_id"]))
    else:
        if parent:
            last = site.json("threads/" + thread)["thread"]
            require(last["request_id"] == parent["request_id"] and last["status"] == "completed",
                    "原聊天已改变，请核实前序")
        start = time.monotonic()
        fields = dict(request_id=str(uuid.uuid4()), model=MODEL, effort=EFFORT, content=task["prompt"])
        if thread:
            fields["thread_id"] = thread
        if task["files"]:
            fields["upload_ids"] = json.dumps([site.upload(Path(path)) for path in task["files"]])
        state = dict(identity, generation=site.generation, request_id=fields["request_id"], firstVisibleMs=None)
        save(state_path, state, first=True)
        print(f"{n} 提交", flush=True)
        receipt = site.submit(fields)
    key = uid(state["request_id"])
    require(receipt["request_id"] == key and (not thread or receipt["thread_id"] == thread))
    thread = uid(receipt["thread_id"])
    require(state.get("thread_id", thread) == thread)
    state["thread_id"] = thread
    save(state_path, state)

    def elapsed():
        return None if resumed else round((time.monotonic() - start) * 1000)

    def visible(value):
        if value.strip() and state["firstVisibleMs"] is None and not resumed:
            state["firstVisibleMs"] = elapsed()
            save(state_path, state)
            print(f"{n} 接口首段 {state['firstVisibleMs']} ms", flush=True)

    status = receipt["status"]
    deadline = time.monotonic() + 1900
    revision, question = 0, None
    while status == "processing":
        require(time.monotonic() < deadline, "等待超时，保留请求编号")
        poll = site.json(f"threads/{thread}/progress?request_id={key}&after={revision}")
        require(poll["request_id"] == key)
        status, revision = poll["status"], poll["revision"]
        if poll.get("stage") == "正在回答":
            visible(poll.get("text", ""))
        if poll.get("question") and poll["question"]["id"] != question:
            question = poll["question"]["id"]
            print(f"{n} 有追问，请在该本机测试站处理", flush=True)
        if status == "processing":
            time.sleep(.25)

    history = site.json("threads/" + thread)
    require(status in ("completed", "failed") and history["thread"]["request_id"] == key)
    user, answer = history["messages"][-2:]
    require(user["role"] == "user" and answer["role"] == "assistant"
            and all(m["request_id"] == key for m in (user, answer)))
    if status == "completed":
        visible(answer["content"])
    files = []
    names = {"回复.md", "done.json"}
    require(len(answer["files"]) <= 500 and sum(f["size"] for f in answer["files"]) <= 5000 * 1024**2)
    for item in answer["files"]:
        name = item["name"]
        require(name.casefold() not in names and not name.endswith((" ", ".")) and
                not getattr(os.path, "isreserved", lambda _: False)(name), "成品文件名冲突")
        names.add(name.casefold())
        digest = site.download(item, local(folder, name))
        files.append(dict(name=name, size=item["size"], sha256=digest))
    total = elapsed()
    reply = local(folder, "回复.md")
    raw = answer["content"].encode()
    if not reply.exists():
        with reply.open("xb") as stream:
            stream.write(raw)
    require(reply.read_bytes() == raw)
    require(user["content"] == task["prompt"].strip() and len(user["files"]) == len(task["files"]))
    for path, attachment in zip(map(Path, task["files"]), user["files"]):
        require(path.name == attachment["name"] and site.download(attachment) == sha(path))
    require(fingerprint(task) == task["inputSha256"])
    done.update(identity, status=status, model=answer["model"], effort=answer["effort"], files=files,
                firstVisibleMs=state["firstVisibleMs"], downloadedMs=total, restarted=True if n == 71 else None,
                events=events(root, key), clock=None if resumed else CLOCK)
    save(done_path, done)
    print(f"{n} {status} {total} ms，{len(files)} 个文件", flush=True)
    require((answer["model"], answer["effort"]) == (MODEL, EFFORT), "本次回执的模型或强度不同")
    return status


def run(root, port, ids, *, paid=False, duel=None, restarted=False):
    require(71 not in ids or ids == [71] or 70 in ids, "第 71 题须在处理器重启后单独运行")
    site = Preview(port, paid)
    for task in suite(root, ids, duel):
        status = run_one(site, local(root, "native"), task, restarted)
        require(status == "completed", "本题失败，保留记录并停止后续提交")
        if task["id"] == 70:
            print("已暂停，重启测试处理器后单独运行第 71 题。", flush=True)
            break


def main():
    parser = argparse.ArgumentParser(description="仅通过本机合成站逐题提交，按原请求编号续读。")
    parser.add_argument("root", type=Path)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--ids", nargs="+", type=int, required=True)
    parser.add_argument("--duel", type=Path)
    parser.add_argument("--restarted", action="store_true")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", action="store_true", help="仅固定回包")
    mode.add_argument("--paid", action="store_true", help="仅单独获授权后使用，消耗真实额度")
    args = parser.parse_args()
    try:
        run(args.root.resolve(strict=True), args.port, args.ids, paid=args.paid, duel=args.duel, restarted=args.restarted)
    except (Stop, OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError) as error:
        print(str(error) if isinstance(error, Stop) else "采集失败，请核对本机测试站和对照清单。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
