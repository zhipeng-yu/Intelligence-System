"""A single native turn over the signed Codex App Server stdio protocol."""
from __future__ import annotations

import threading
from collections import deque
import json
import math
from pathlib import Path
import re
import time
from urllib.parse import unquote, urlsplit
import uuid

from .workbench_execution import Cancelled, ExecutorOffline, TaskError
from .workbench_native_images import decode

STAGES = {"commandExecution": "正在处理", "fileChange": "正在制作文件",
          "webSearch": "正在查找资料", "imageView": "正在阅读附件",
          "imageGeneration": "正在生成图片", "contextCompaction": "正在处理"}
QUOTA = "本周额度不足，处理已停止。已上报的用量会计入本周。"
ENVIRONMENT = "ledu"
LOCAL = "local"
PROBE_AFTER = 60
PROBE_GRACE = 60
PROBE_ID = "ledu-executor-health"


def identifier(value):
    if str(uuid.UUID(value)) != value:
        raise ValueError
    return value


class MissingThread(Exception):
    """The signed server positively reported that it has no saved rollout."""


class TurnMismatch(TaskError):
    """The thread belongs to this chat but its last receipt cannot be reused."""


class MissingCut(TaskError):
    """No verified native prefix exists. Raised before opening a new turn."""


# Only ordinary, correlated MCP form input belongs in the teacher's chat.
# URL verification, credentials, approvals and unrelated turns stay on the host.
_PRIVATE_FORM = re.compile(
    r"(?i)password|passcode|passwd|credential|secret|token|oauth|authenticat|authoriz|api.?key|"
    r"sign.?in|log.?in|permission|approv|consent|one.?time|\botp\b|验证码|密码|口令|密钥|凭据|登录|授权|批准|权限")
_SKIP = "跳过此项"
_CANCEL = "取消本次填写"


def public_form(params):
    schema = params["requestedSchema"]
    message = params["message"]
    fields = schema["properties"]
    if (params.get("mode", "form") not in ("form", "openai/form", "openaiForm") or params.get("url")
            or schema.get("type") != "object" or not isinstance(message, str)
            or not isinstance(fields, dict) or not 1 <= len(fields) <= 10
            or _PRIVATE_FORM.search(json.dumps([message, schema], ensure_ascii=False))):
        raise ValueError
    questions = []
    for name, field in fields.items():
        kind = field["type"]
        label = {"boolean":"是或否", "number":"数字", "integer":"整数", "string":"文字"}[kind]
        optional = name not in schema.get("required", [])
        if field.get("writeOnly") or field.get("format") or field.get("oneOf") or field.get("anyOf"):
            raise ValueError
        options = ["是","否"] if kind == "boolean" else field.get("enum") or []
        if (not isinstance(options, list) or any(not isinstance(x,str) or not x.strip() or
                len(x.encode("utf-16-le")) > 1000 or x in (_SKIP, _CANCEL) for x in options)):
            raise ValueError
        title = " · ".join(str(v) for v in [message if not questions else "", field.get("title") or name,
                                           field.get("description"), label] if v)
        options = options + ([_SKIP] if optional else [])
        if len(options) > 10 or len(title.encode("utf-16-le")) > 2000 or "\0" in title:
            raise ValueError
        questions.append(dict(id=name, question=title, options=[dict(label=v) for v in options]))
    return questions


def form_response(schema, values):
    if all(value == _CANCEL for value in values):
        return {"action": "cancel"}
    content = {}
    for (key, field), value in zip(schema["properties"].items(), values):
        if value == _SKIP and key not in schema.get("required", []):
            continue
        kind = field["type"]
        if kind == "boolean":
            value = {"是": True, "否": False, "true": True, "false": False}[value.strip().lower()]
        elif kind in ("number", "integer"):
            value = int(value) if kind == "integer" else float(value)
            if not math.isfinite(value) or not field.get("minimum", value) <= value <= field.get("maximum", value):
                raise ValueError
        elif not field.get("minLength", 0) <= len(value) <= field.get("maxLength", len(value)):
            raise ValueError
        if "enum" in field and value not in field["enum"]:
            raise ValueError
        content[key] = value
    return {"action": "accept", "content": content}


class Rpc:
    def __init__(self, child, cancelled, sequence=0):
        self.child = child
        self.cancelled = cancelled
        self.number = sequence
        self.reusable = False
        self.activity = None
        self.pending = deque()
        self.active = False
        self.questions = []
        self.delivery_issues = []
        self.poll_question = None
        self.turn = None
        self.finished = threading.Event()
        self.writing = threading.Lock()
        self.last_event = time.monotonic()
        self.probing = False
        self.environment_id = ENVIRONMENT
        self.usage = None
        self.final_received = False
        self.interrupted = False
        self.sent_at = 0
        self.failure = None
        if sequence:
            return
        self.call("initialize", clientInfo={"name": "ledu_workbench", "version": "2.0.0"},
                  capabilities={"experimentalApi": True})
        self.send({"method": "initialized"})

    def healthy(self):
        """Allow a quiet turn to run while the official server still responds.

        Called by the process monitor, never by the possibly blocked reader.
        A probe must not block lease cancellation on a full stdin pipe.
        """
        if self.finished.is_set():
            return True
        # Another chat can consume the balance while this thread is quiet.
        # Keep the final receipt and delivery if the answer has already arrived.
        if self.usage and not self.final_received and self.usage.exhausted():
            self.failure = TaskError(QUOTA)
            return False
        if self.activity and self.activity.stop_at and time.monotonic() - self.activity.stop_at > 6:
            self.failure = self.activity.stopped()
            return False
        if self.child.poll() is not None:
            return False
        silence = time.monotonic() - self.last_event
        if silence < PROBE_AFTER:
            return True
        if self.turn and not self.probing:
            def check():
                try:
                    self.send({"id": PROBE_ID, "method": "environment/status",
                               "params": {"environmentId": self.environment_id}})
                except (OSError, ValueError, Cancelled):
                    pass
            self.probing = True
            threading.Thread(target=check, daemon=True).start()
        return silence < PROBE_AFTER + PROBE_GRACE

    def send(self, message, *, on_sent=None):
        if self.cancelled():
            raise Cancelled
        with self.writing:
            self.child.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
            self.child.stdin.flush()
            if on_sent:
                # Same order as the serialized writes, even across relay threads.
                self.sent_at = max(self.sent_at + 1, time.time_ns() // 1000)
                on_sent(self.sent_at)

    def ask(self, event, form=None):
        params = event["params"]
        group = (params["threadId"], params["turnId"])
        questions = [q for q in params["questions"] if not q.get("isSecret")]
        if group != self.turn or not questions or self.poll_question is None:
            self.send({"id": event["id"], "result": {"answers": {}}})
            return
        blocking = params["isBlocking"]
        query = dict(question_id=str(uuid.uuid4()), blocking=blocking, questions=[
            {"title": q["question"], "options": [{"label": o["label"], "description": o["description"]}
                      if o.get("description") else o["label"] for o in q.get("options") or []]}
            for q in questions])
        if form is not None:
            for q in query["questions"]:
                q["form"] = True
        wait_ms = params.get("autoResolutionMs") or 0
        deadline = time.monotonic() + wait_ms / 1000 if wait_ms > 0 and not blocking else None

        def relay():
            answers = {}
            def exhausted():
                if self.usage and self.usage.exhausted():
                    self.failure = TaskError(QUOTA)
                    return True
                return False

            try:
                while not self.finished.is_set() and not self.cancelled():
                    if exhausted():
                        return
                    if deadline and time.monotonic() >= deadline:
                        break
                    response = self.poll_question(query)
                    if response is None:
                        # A brief website outage must not discard a pending
                        # question. Reuse its id, never restart the turn.
                        self.finished.wait(0.8)
                        continue
                    values = response.get("answers")
                    if values is not None:
                        if (len(values) != len(questions)
                                or not all(isinstance(v, str) and v.strip() for v in values)):
                            raise ValueError
                        answers = {q["id"]: {"answers": [v]} for q, v in zip(questions, values)}
                        break
                    self.finished.wait(0.8)
            except Exception:
                if blocking:
                    self.failure = TaskError("未能收到补充信息，请在下一条消息里补充。")
                    return
            close = dict(query, questions=[])

            def record(at):
                close["sent_at"] = at
                self.activity.answered(query, values, at)

            if not self.finished.is_set() and not self.cancelled() and not exhausted():
                try:
                    result = {"answers": answers}
                    if form is not None:
                        try:
                            result = form_response(form, values)
                        except (TypeError, KeyError, ValueError, OverflowError):
                            result = {"action": "cancel"}
                            if self.activity:
                                self.activity.note("工具表单填写格式不符，未发送给工具。", "failed")
                        if result["action"] != "accept":
                            answers = {}
                    message = {"id": event["id"], "result": result}
                    if answers and self.activity:
                        self.send(message, on_sent=record)
                    else:
                        self.send(message)
                except (OSError, ValueError, Cancelled):
                    self.failure = TaskError("未能发送补充信息，请在下一条消息里补充。")
            if not self.finished.is_set() and not self.cancelled():
                try:
                    self.poll_question(close)
                except Exception:
                    pass  # Final receipt also carries sent question IDs.

        # Blocking is enforced by the official server. Keep reading usage,
        # disconnection events and probe replies while it waits for a teacher.
        threading.Thread(target=relay, daemon=True).start()

    def read(self):
        # stdio is newline-delimited JSON. A byte budget here could split a
        # valid event or end a healthy turn after many small tool updates.
        line = self.child.stdout.readline()
        if not line.endswith(b"\n"):
            raise ValueError
        event = json.loads(line)
        self.last_event = time.monotonic()
        if self.activity and str(event.get("id", "")).startswith("live-") and "method" not in event:
            self.activity.received(event)
            return {}
        if event.get("id") == PROBE_ID and "method" not in event:
            if not self.probing or (event.get("result") or {}).get("status") != "ready":
                raise ValueError
            self.probing = False
            return {}
        method = event.get("method")
        if method == "account/updated" and event["params"].get("authMode") is None:
            raise ExecutorOffline
        if method == "thread/environment/disconnected" and event["params"].get("environmentId") == self.environment_id:
            raise ValueError
        if method == "model/rerouted":
            raise ValueError
        if method and "id" in event:
            self.respond(event)
            return {}
        return event

    def respond(self, event):
        method, params = event["method"], event["params"]
        if method == "item/tool/requestUserInput":
            return self.ask(event)
        # The signed server handles normal local tools under never. A separate
        # approval or OAuth challenge isn't consent to change host permissions.
        elif method == "mcpServer/elicitation/request":
            if self.turn and self.turn == (params.get("threadId"), params.get("turnId")) and self.poll_question:
                try:
                    questions = public_form(params)
                except (ValueError, TypeError, AttributeError, KeyError):
                    if self.activity:
                        self.activity.note("工具要求登录、授权或当前网页不支持的表单，未转发。", "unreported")
                else:
                    return self.ask(dict(event, params=dict(threadId=self.turn[0], turnId=self.turn[1],
                                    questions=questions, isBlocking=True)), params["requestedSchema"])
            result = {"action": "cancel"}
        elif method in ("item/commandExecution/requestApproval", "item/fileChange/requestApproval"):
            result = {"decision": "decline"}
        elif method == "item/permissions/requestApproval":
            result = {"permissions": {}, "scope": "turn"}
        elif method in ("execCommandApproval", "applyPatchApproval"):
            result = {"decision": "denied"}
        else:
            # Client-side tool, credential, OAuth and attestation requests
            # are never forwarded to either the host or a teacher.
            self.send({"id": event["id"], "error": {"code": -32601, "message": "Unsupported"}})
            return
        self.send({"id": event["id"], "result": result})

    def question(self, item_id, index, question):
        title = question.get("title")
        if not isinstance(title, str) or not title.strip() or question.get("isSecret"):
            return
        self.questions.append(question)
        if self.activity:
            self.activity.question(item_id, index, title, question.get("options") or [])

    def call(self, method, **params):
        self.number += 1
        self.send({"id": self.number, "method": method, "params": params})
        while True:
            event = self.read()
            if event.get("id") == self.number:
                if "error" in event:
                    error = event["error"]
                    if (not self.active and error["code"] == -32600 and (
                            method in ("thread/resume", "thread/delete") and
                            error["message"] == "no rollout found for thread id " + params["threadId"]
                            or method == "thread/read" and
                            error["message"] == "thread not loaded: " + params["threadId"])):
                        raise MissingThread
                    raise ValueError
                return event["result"]
            # Resolving a new child or reading an image can interleave with
            # another thread's usage or completion, even before turn/start returns.
            if self.active and event.get("method") in (
                    "item/started", "item/agentMessage/delta", "item/commandExecution/outputDelta",
                    "item/plan/delta", "item/fileChange/outputDelta", "item/mcpToolCall/progress",
                    "item/completed", "turn/started",
                    "turn/completed", "turn/plan/updated", "thread/tokenUsage/updated", "thread/settings/updated"):
                self.pending.append(event)

    def login(self, check_limits=False):
        account = self.call("account/read", refreshToken=False)["account"]
        if not account or account.get("type") != "chatgpt":
            raise ExecutorOffline
        if check_limits:
            limits = self.call("account/rateLimits/read")["rateLimits"]
            if limits.get("rateLimitReachedType") or limits.get("spendControlReached"):
                raise ExecutorOffline
        return True

    def fork_before(self, point, parent, source, opts):
        """Resolve a website position only against the verified paginated source."""
        try:
            saved = identifier(parent["codex"])
            info = self.call("thread/read", threadId=saved, includeTurns=False)["thread"]
            self.check_owner(info, point["source"], saved, parent, deleting=parent["total"] == 0)
            turns, cursor = [], None
            while True:
                page = self.call("thread/turns/list", threadId=saved, limit=100, sortDirection="asc",
                                 itemsView="notLoaded", deferImages=True, cursor=cursor)
                turns.extend(page["data"])
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            position = point["position"]
            through = point.get("through_prior")
            valid_cut = position == len(turns) if through else 0 <= position < len(turns)
            if (not turns or len(turns) != point["turns"] or not valid_cut
                    or turns[-1]["id"] != parent["turn"]):
                raise MissingCut("官方会话与网站历史轮次不一致，无法定位原问题。原聊天已保留。")
            cut = {"lastTurnId": parent["turn"]} if through else {"beforeTurnId": identifier(turns[position]["id"])}
            result = self.call("thread/fork", threadId=saved, threadSource=source, excludeTurns=True,
                               deferGoalContinuation=True, **cut, **opts)
            tid = identifier(result["thread"]["id"])
            tail = self.call("thread/turns/list", threadId=tid, limit=1, sortDirection="desc",
                             itemsView="notLoaded", deferImages=True)["data"]
            expected = [turns[position - 1]["id"]] if position else []
            if tid == saved or [t["id"] for t in tail] != expected:
                raise ValueError
            return result
        except MissingThread:
            raise MissingCut("未找到官方会话，无法定位分支轮次。") from None
        except (ValueError, KeyError, TypeError):
            raise TaskError("未能从官方会话的指定轮次创建分支。原聊天已保留，请检查本机 Codex 会话和版本。") from None

    def open(self, connection, root, home, provider, model, effort, previous, *, source=None, branch=None):
        local = connection is None
        self.environment_id = LOCAL if local else ENVIRONMENT
        if not local:
            self.call("environment/add", environmentId=ENVIRONMENT, **connection)
            info = self.call("environment/info", environmentId=ENVIRONMENT)
            uri = urlsplit(info["cwd"])
            if uri.scheme != "file" or uri.netloc or Path(unquote(uri.path).lstrip("/")) != root:
                raise ExecutorOffline
        if self.call("environment/status", environmentId=self.environment_id)["status"] != "ready":
            raise ExecutorOffline
        env = {"environmentId": self.environment_id, "cwd": str(root), "runtimeWorkspaceRoots": [str(root)]}
        opts = dict(model=model, modelProvider=provider,
                    cwd=str(root), runtimeWorkspaceRoots=[str(root)],
                    approvalPolicy="never", sandbox="danger-full-access" if local else "read-only")
        if not local:
            opts["useSearchMcp"] = False
        if effort != "default":
            opts["config"] = {"model_reasoning_effort": effort}
        forked_from = previous.get("forked_from") if previous else None
        if branch:
            point, parent = branch
            forked_from = parent["codex"]
            result = self.fork_before(point, parent, source, opts)
        elif previous:
            if source:
                saved = identifier(previous["codex"])
                info = self.call("thread/read", threadId=saved, includeTurns=False)["thread"]
                self.check_owner(info, source, saved, previous)
            result = self.call("thread/resume", threadId=identifier(previous["codex"]),
                               excludeTurns=True, **opts)
        else:
            if source:
                opts.update(threadSource=source, historyMode="paginated")
            result = self.call("thread/start", environments=[env], allowProviderModelFallback=False, **opts)
        thread = result["thread"]
        tid = identifier(thread["id"])
        # A resumed rollout can still list the previous "ledu" environment.
        # Rebind it to this lease's actual cwd before any turn can run.
        expected = {"type": "dangerFullAccess"} if local else {"type": "readOnly", "networkAccess": False}
        if (thread["ephemeral"] is not False or result.get("isolatedDynamicTools")
                or not Path(thread["path"].removeprefix("\\\\?\\")).is_relative_to(home / "sessions")
                or thread["parentThreadId"] or thread["forkedFromId"] != forked_from
                or thread["status"]["type"] != "idle"
                or (not local and result["instructionSources"]) or result["approvalPolicy"] != "never"
                or result["sandbox"] != expected
                or result["modelProvider"] != provider or result["model"] != model
                or effort != "default" and result["reasoningEffort"] != effort
                or not previous and (thread["environments"] != [env] or thread["turns"])
                or previous and tid != previous["codex"]
                or previous and not local and not any(
                    e["environmentId"] == ENVIRONMENT for e in thread["environments"])):
            raise ExecutorOffline
        if source:
            self.check_owner(thread, source, tid, previous, forked_from=forked_from)
        if previous:
            self.call("thread/settings/update", threadId=tid, environments=[env])
            selected = self.call("thread/read", threadId=tid, includeTurns=False)["thread"]
            if selected["id"] != tid or selected["environments"] != [env]:
                raise ExecutorOffline
        return tid, env

    def check_owner(self, thread, source, tid, previous, *, deleting=False, forked_from=None):
        # A desktop user may have opened or continued a service thread.
        # Only resume the exact last turn acknowledged by this chat.
        if (thread.get("id") != tid or thread.get("threadSource") != source or thread.get("sessionId") != tid
                or thread.get("parentThreadId")
                or thread.get("forkedFromId") != (previous.get("forked_from") if previous else forked_from)
                or thread.get("historyMode") != "paginated"):
            raise ValueError
        if previous:
            turns = self.call("thread/turns/list", threadId=tid, limit=1, sortDirection="desc",
                              itemsView="notLoaded", deferImages=True)["data"]
            if deleting and not turns and not previous.get("turn"):
                return
            if (len(turns) != 1 or not previous.get("turn") or turns[0]["id"] != identifier(previous["turn"])
                    or turns[0]["status"] != ("interrupted" if previous.get("interrupted") else "completed")
                    and not (deleting and previous["total"] == 0)):
                raise TurnMismatch("原生会话末轮与已保存的回执不一致，未接入该会话。")

    def run(self, tid, env, inputs, model, effort, baseline, usage, progress, observe,
            agents, checkpoint):
        if usage.exhausted():
            raise TaskError(QUOTA)
        self.usage = usage
        self.activity = getattr(progress, "activity", None)
        if self.activity:
            self.activity.check()
        self.active = True
        meters = {tid: usage.begin()}
        before = {tid: baseline, **agents}
        totals = before.copy()
        models = {tid: model}
        live = {}

        def register_child(child, selected=None):
            if child in meters:
                return
            info = self.call("thread/read", threadId=identifier(child), includeTurns=False)["thread"]
            if (info["id"] != child or info["parentThreadId"] not in before
                    or info["sessionId"] != tid or info["environments"] != [env]):
                raise ValueError
            meters[child] = usage.begin()
            models[child] = info.get("model") or selected or model
            if child not in agents:
                agents[child] = totals[child] = before[child] = 0
                checkpoint()

        started = time.monotonic()
        policy = ({"type": "dangerFullAccess"} if self.environment_id == LOCAL else
                  {"type": "externalSandbox", "networkAccess": "enabled"})
        # Omission keeps the previous client's active context on resume or fork.
        # An empty map clears it without rewriting the thread's recorded history.
        turn = self.call("turn/start", threadId=tid, input=inputs, model=model,
                         environments=[env], sandboxPolicy=policy, approvalPolicy="never",
                         additionalContext={},
                         **({"effort": effort} if effort != "default" else {}))
        turn_id = identifier(turn["turn"]["id"])
        final, public, draft = None, None, ""
        updates = {}
        root = Path(env["cwd"])
        # The worker can project the latest immutable draft at send time.
        # Plain progress callbacks still receive only public strings.
        buffered = getattr(progress, "buffered_answers", False) is True
        self.turn = tid, turn_id
        checkpoint()
        live[tid] = turn_id
        if self.activity:
            self.activity.bind(self, env["cwd"])
        images = {}
        timings = {}

        while True:
            event = self.pending.popleft() if self.pending else self.read()
            method, data = event.get("method"), event.get("params", {})
            sender = data.get("threadId")
            if method == "turn/started" and sender in agents and sender not in meters:
                register_child(sender)
            if sender not in meters:
                continue
            main = sender == tid
            if method == "thread/settings/updated":
                settings = data["threadSettings"]
                if (settings["environments"] != [env] or main and (settings["model"] != model
                        or effort != "default" and settings["effort"] != effort)):
                    raise ValueError
                models[sender] = settings["model"]
            if not main and method == "turn/started":
                models[sender] = data["turn"].get("model") or models[sender]
                live[sender] = identifier(data["turn"]["id"])
                usage.begin(meters[sender])
            if not main and method == "turn/started" and self.activity:
                self.activity.event(method, data, sender)
            if method == "turn/completed":
                if not main:
                    if data["turn"]["id"] == live.get(sender):
                        if self.activity:
                            self.activity.event(method, data, sender)
                        del live[sender]
                    continue
                done = data["turn"]
                if done["id"] != turn_id:
                    continue
                self.active = False
                if self.activity and done["status"] == "interrupted" and self.activity.stop_at:
                    self.interrupted = True
                    checkpoint()
                    self.activity.check()
                if done.get("error") or done["status"] != "completed":
                    if (done.get("error") or {}).get("codexErrorInfo") in ("unauthorized", "usageLimitExceeded"):
                        raise ExecutorOffline
                    raise ValueError
                if baseline is None or totals[tid] <= baseline:
                    raise TaskError("本次未收到模型用量，暂时无法确认结果，请联系管理员。")
                # The signed server may finish the parent before background
                # work. Preserve every receipt, flag any interrupted totals.
                if len(live) > 1 and self.activity:
                    self.activity.note("主任务已结束，仍有子任务未回报完成。其结果和用量可能不完整。", "unreported")
                for child in live.keys() - {tid}:
                    usage.begin(meters[child])
                break
            if sender not in live or data.get("turnId") != live[sender]:
                continue
            if self.activity and method in ("item/started", "item/completed", "turn/plan/updated"):
                self.activity.event(method, data, None if main else sender)
            if method == "thread/tokenUsage/updated":
                count = data["tokenUsage"]["total"]["totalTokens"]
                if main and baseline is None:
                    # Forks and confirmed stops inherit a cumulative total. The first
                    # new official event identifies this request's own delta.
                    last = data["tokenUsage"]["last"]["totalTokens"]
                    if type(last) is not int or not 0 < last <= count:
                        raise ValueError
                    baseline = before[tid] = totals[tid] = count - last
                if type(count) is not int or count < totals[sender] or count > (1 << 53) - 1:
                    raise ValueError
                totals[sender] = count
                if not main:
                    agents[sender] = count
                if self.activity and not main:
                    self.activity.event("usage", count - before[sender], sender)
                usage.record(meters[sender], count - before[sender], models[sender])
                if usage.exhausted() and final is None:
                    raise TaskError(QUOTA)
            elif method == "item/commandExecution/outputDelta" and main and self.activity:
                self.activity.output_delta(data)
            elif main and self.activity and method in ("item/plan/delta", "item/fileChange/outputDelta",
                                                       "item/mcpToolCall/progress"):
                self.activity.tool_update(method, data)
            elif method == "item/agentMessage/delta":
                if main and self.activity and data["itemId"] in updates:
                    key = data["itemId"]
                    updates[key] += data["delta"]
                    text = public_text(updates[key], root, partial=True)
                    self.activity.event("commentary", dict(id=key, text=text, partial=True))
                if main and public and data["itemId"] == public:
                    draft += data["delta"]
                    if buffered:
                        progress(draft, "正在回答", draft_root=root)
                    elif progress:
                        progress(public_text(draft, root, partial=True), "正在回答")
            elif method in ("item/started", "item/completed"):
                item = data["item"]
                kind, key = item["type"], item["id"]
                opening = method == "item/started"
                if kind == "subAgentActivity" and item["kind"] == "started":
                    register_child(item["agentThreadId"], item.get("model"))
                    if self.activity and opening:
                        self.activity.event("turn/started", {}, item["agentThreadId"])
                elif kind == "collabAgentToolCall" and item["tool"] == "spawnAgent":
                    for child in item["receiverThreadIds"]:
                        register_child(child, item.get("model"))
                if main and kind == "agentMessage":
                    moderation = item.get("moderation") or {}
                    if moderation.get("moderated") or (moderation.get("display") or {}).get("mode") in ("hide", "block"):
                        if self.activity:
                            self.activity.event("commentary", dict(id=key, text=""))
                        if progress:
                            progress("", "正在处理")
                        raise ValueError
                    if self.activity and item.get("phase") in ("commentary", "partial_answer"):
                        if opening:
                            updates[key] = ""
                        else:
                            updates.pop(key, None)
                            self.activity.event("commentary", dict(id=key, text=public_text(item["text"], root)))
                    if not opening:
                        for index, q in enumerate(item.get("questions") or []):
                            self.question(key, index, q)
                    public = key if opening and item.get("phase") in ("final_answer", None) else None
                    if public:
                        draft = final or ""
                    if not opening and item.get("phase") in ("final_answer", None):
                        # A structured question can be emitted in its own empty
                        # message. It must not replace an earlier answer.
                        if final is None:
                            final = item["text"]
                        elif item["text"]:
                            final += item["text"]
                        self.final_received = True
                elif kind in STAGES:
                    # A parallel command can overlap the parent's answer or
                    # reuse another thread's item id. Keep its timing separate.
                    tool_id = sender, key
                    if opening:
                        timings[tool_id] = time.monotonic()
                        if progress and not draft and not final:
                            progress("", STAGES[kind])
                    else:
                        elapsed = time.monotonic() - timings.pop(tool_id, started)
                        if self.activity and not timings and not draft and not final:
                            progress("", "正在处理")
                        if observe:
                            observe({"event": "tool_done", "name": kind,
                                     "elapsed": round(1000 * elapsed),
                                     "status": item.get("status", "completed")})
                        if kind == "imageGeneration":
                            if item.get("status") != "completed" or item.get("failure"):
                                if main:
                                    images.pop(key, None)
                            else:
                                if main:
                                    images[key] = item
                                usage.image()

        self.reusable = not agents and not self.questions
        result = []
        for item in images.values():
            try:
                b64 = item.get("result")
                if not b64:
                    image = self.call("thread/images/read", threadId=tid, turnId=turn_id, itemId=item["id"], index=0)
                    b64 = image.get("result") or image.get("url")
                result.append((item.get("savedPath"), decode(b64)))
            except (ValueError, TaskError, KeyError, TypeError):
                self.delivery_issues.append("image")
        return final or "", result, totals[tid]


def public_text(text, root, partial=False):
    for prefix in (str(root), root.as_posix()):
        text = text.replace(prefix + "\\", "").replace(prefix + "/", "")
    # Drive letters must start a path, not end a URI scheme. Only withhold
    # an unfinished local prefix at the tail, never subsequent public text.
    if partial:
        text = re.sub(r"(?i)(?<![a-z0-9])(?:[a-z]:[\\/]users[\\/][^\\/\r\n]*|(?:file:///|sandbox:)[^\s)]*)\Z", "", text)
        for prefix in (str(root), root.as_posix()):
            if len(prefix) > 3:
                for n in range(min(len(text), len(prefix)), 3, -1):
                    if text.endswith(prefix[:n]):
                        text = text[:-n]
                        break
    # An example such as C:\Users\Sample\ must stay literal.
    home = re.escape(Path.home().as_posix()).replace("/", r"[\\/]")
    return re.sub(r"(?i)(?<![a-z0-9])" + home + r"[\\/]", "~/", text)
