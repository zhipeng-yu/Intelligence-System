"""Loopback-only Responses fixture for the real signed Windows App/Exec servers."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import os
import sys
import tempfile
import threading
import time
import uuid

from automation.workbench_execution import clean_environment
from automation.workbench_current_login import CurrentLogin
from automation.workbench_native_session import Native
from automation.workbench_worker import Site, _cleanup_path, run, watch_input


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        if self.path != "/v1/responses" or "Authorization" in self.headers:
            self.send_error(403)
            return
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(name, **params):
            body = json.dumps({"type": "response." + name, **params})
            self.wfile.write(("data: " + body + "\n\n").encode())
            self.wfile.flush()

        response_id = "resp_" + uuid.uuid4().hex
        emit("created", response={"id": response_id})
        item = self.server.reply(req)
        if "--events" in sys.argv:
            for index in range(70):
                text = f"进度 {index}，解释 Token 计费规则，核对 10000000 点。key: 中文释义。" + "说明" * 360
                note = dict(answer(text), phase="commentary")
                emit("output_item.added", item=note)
                emit("output_text.delta", item_id=note["id"], delta=text)
                emit("output_item.done", item=note)
            item = answer("    前文。https://example.org/lesson 后文仍应显示。"
                          "[参考](https://example.org/article) " + "文" * 60001 + "🙂END")
        stream = "--stream" in sys.argv
        if stream:
            label = req["input"][-1]["content"][0]["text"]
            if "PAUSE" in label:
                time.sleep(3.5)
            item = answer("夏" * 12 if "SHORT" in label else ("秋" if "PAUSE" in label else "春") * 100)
        emit("output_item.added", item=dict(item, content=[]) if stream else item)
        if stream:
            for letter in item["content"][0]["text"]:
                emit("output_text.delta", item_id=item["id"], delta=letter)
                time.sleep(.02 if letter == "夏" else .04)
        elif item["type"] == "message":
            emit("output_text.delta", item_id=item["id"], delta=item["content"][0]["text"])
        if "--events" in sys.argv:
            time.sleep(4)  # inspect live DOM before the authoritative completion
        emit("output_item.done", item=item)
        emit("completed", response={"id": response_id, "usage": {"input_tokens": 120, "output_tokens": 30,
             "total_tokens": 150, "input_tokens_details": {"cached_tokens": 20},
             "output_tokens_details": {"reasoning_tokens": 5}}})


def code(source):
    return dict(type="custom_tool_call", id="fc_" + uuid.uuid4().hex,
                call_id="call_" + uuid.uuid4().hex, name="exec", namespace="functions", input=source)


def answer(text):
    return dict(type="message", id="msg_" + uuid.uuid4().hex, role="assistant",
                phase="final_answer", content=[dict(type="output_text", text=text)])


def sample(req):
    # Only canned code. No interpolation of user content, filenames or paths.
    items = req["input"]
    if items[-1]["type"] not in ("custom_tool_call_output", "function_call_output"):
        script = """from pathlib import Path
from PIL import Image, ImageDraw
from openpyxl import Workbook, load_workbook
from runpy import run_path
p = Path('out')
p.mkdir(exist_ok=True)
tools = Path('drafts/scripts')
version = tools / 'version.py'
if list(Path('in').glob('*.xlsx')):
    b = load_workbook(p/'汇总.xlsx')
    Image.open(p/'班级.png').verify()
    v = run_path(str(version))['revision'] + 1
    assert b.active['D1'].value == v - 1
    assert (tools.parent / 'note.txt').read_text() == 'private draft'
else:
    tools.mkdir(parents=True)
    (tools.parent / 'note.txt').write_text('private draft')
    v = 1
    b = Workbook()
    b.active.append(['Class','Count'])
    b.active.append(['A',18])
    b.active.append(['B',24])
    b.active.append(['Total','=SUM(B2:B3)'])
version.write_text('revision = ' + str(v))
b.active['D1'] = v
b.save(p/'汇总.xlsx')
im=Image.new('RGB',(840,216),'#f3f6fa')
d=ImageDraw.Draw(im)
for i,n in enumerate((18,24)):
    y=36+i*80
    d.text((28,y+6),chr(65+i),fill='#182334',font_size=30)
    d.rounded_rectangle((80,y,80+n*26,y+50),10,fill=('#427cb1','#d35442')[i])
    d.text((104+n*26,y+4),str(n),fill='#182334',font_size=30)
im.save(p/'班级.png')
print('CHECKED',v)
"""
        # Windows PowerShell 5 defaults to ASCII for native pipelines.
        cmd = "$OutputEncoding = [Text.UTF8Encoding]::new($false)\n@'\n" + script + "\n'@ | python -X utf8 -"
        return code("text(await tools.exec_command(" + json.dumps({"cmd": cmd}) + "))")
    if "CHECKED" not in str(items[-1]["output"]):
        return answer("本地离线演练中未取得计算结果。")
    v = sum(m.get("role") == "assistant" for m in items) + 1
    return answer(f"## 班级人数汇总\n\n两个班共 **42 人**。本轮为第 {v} 版。\n\n"
                  "| 班级 | 人数 |\n| --- | ---: |\n| A 班 | 18 |\n| B 班 | 24 |\n\n"
                  "![两个班的人数对比](out/班级.png)\n\n"
                  "[下载可编辑表格](out/汇总.xlsx)\n\n本机合成数据，固定回复，未调用在线模型。")


def question(req):
    last = req["input"][-1]
    if last["type"] == "custom_tool_call_output":
        return answer("已收到你选择的周二。" if "周二" in str(last["output"]) else "本机模拟已结束。")
    return code('text(await tools.message_user__request_user_input({questions:[{id:"date",'
                'header:"读书会",question:"读书会安排在哪一天？",options:['
                '{label:"周一",description:"上午，在图书馆举行"},'
                '{label:"周二",description:"下午，在教学楼举行"}]}]}))')


class LoopbackProvider:
    def recorder(self, job):
        from .workbench_native_preview import recorder
        return self.observe or recorder(job)

    provider = "fixture"

    def authenticate(self, rpc, check_limits=False):
        return True

    def launch(self, task):
        args, env = super().launch(task)
        settings = ['model_providers.fixture.name="fixture"', 'model_providers.fixture.wire_api="responses"',
                    'model_providers.fixture.requires_openai_auth=false', 'features.enable_request_compression=false',
                    'model_providers.fixture.request_max_retries=0', 'model_providers.fixture.stream_max_retries=0',
                    f'model_providers.fixture.base_url="http://127.0.0.1:{self.port}/v1"']
        if self.local:
            assert self.server_home != Path.home() / ".codex"
            env["NO_PROXY"] = "127.0.0.1,localhost"
        else:
            env = dict(clean_environment(task), CODEX_HOME=str(self.home), NO_PROXY="*",
                       PATH=str(Path(os.environ["SystemRoot"]) / "System32"))
        return args + [p for setting in settings for p in ("-c", setting)], env


class Fixture(LoopbackProvider, Native):
    pass


class HostFixture(LoopbackProvider, CurrentLogin):
    @property
    def server_home(self):
        return self.home.parent / "synthetic-account"


@contextmanager
def fixture_home():
    # The live browser exercise installs Playwright below a chat directory.
    # Clean long paths exactly as the worker does, keeping CLI paths ordinary.
    root = Path(tempfile.gettempdir()).resolve()
    temp = tempfile.TemporaryDirectory(dir=_cleanup_path(root))
    try:
        yield root / Path(temp.name).name
    finally:
        # Windows may briefly hold the synthetic server's SQLite files.
        for attempt in range(6):
            try:
                temp.cleanup()
                break
            except PermissionError as error:
                if getattr(error, "winerror", None) != 32 or attempt == 5:
                    raise
                time.sleep(.2)


@contextmanager
def fixture(reply=sample, observe=None, *, local=False, port=0):
    with fixture_home() as folder, ThreadingHTTPServer(("127.0.0.1", port), Responses) as server:
        server.reply = reply
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            executor = HostFixture() if local else Fixture()
            executor.observe = observe
            executor.port = server.server_port
            executor.home = folder / "native" / "codex"
            if local:
                executor.server_home.mkdir(parents=True)
            try:
                yield executor
            finally:
                if local:
                    executor.idle.close()
        finally:
            server.shutdown()


if __name__ == "__main__":
    stop = threading.Event()
    threading.Thread(target=watch_input, args=(stop,), daemon=True).start()
    reply = question if "--question" in sys.argv else sample
    if "--events" in sys.argv:
        reply = lambda _: answer("")
    if "--stream" in sys.argv:
        from automation.workbench_worker import Lease
        reply = lambda _: answer("")
        record = Lease.event

        def timed(lease, phase, **fields):
            if phase == "first-text":
                print("first-text", time.time_ns() // 1000000, file=sys.stderr, flush=True)
            record(lease, phase, **fields)

        Lease.event = timed
    if "--live" in sys.argv:
        from tests.workbench_bench.host_delivery import live
        reply = live
    if "--batch" in sys.argv or "--delivery" in sys.argv:
        from tests.workbench_bench.host_delivery import batch, delivery
        reply = batch() if "--batch" in sys.argv else delivery
    if "--parity" in sys.argv:
        from tests.workbench_bench.parity import parity
        reply = parity
    if "--branch" in sys.argv:
        from tests.workbench_bench.branch import branch
        reply = branch
    with fixture(reply, local=True, port=8932 if "--branch" in sys.argv else 0) as executor:
        sys.exit(run(Site(sys.argv[1], os.environ.pop("WORKBENCH_WORKER_KEY"), True), executor, stop))
