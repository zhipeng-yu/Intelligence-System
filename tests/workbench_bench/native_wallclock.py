"""Fixed Responses for native_wallclock.mjs. No real account, model or credentials."""
import json
import os
import re
import sys
import threading

from automation.workbench_worker import Site, run, watch_input
from tests.workbench_native_fixture import answer, code, fixture, question


def download(index):
    url = "https://www.rfc-editor.org/rfc/rfc20.txt"
    digest = "714d11bfcbc001f98cd8a92291a19e3f670c2236ad02771092e0eea826acd13a"
    if index % 2 == 0:
        return f"""curl.exe -fsS --max-time 20 {url} -o curl{index}.txt
if ($LASTEXITCODE -ne 0 -or (Get-FileHash curl{index}.txt).Hash -ne '{digest}') {{ exit 1 }}
Write-Output 'NET={index};'"""
    return f"""@'
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen
with urlopen('{url}', timeout=15) as response:
    assert response.status == 200
    data = response.read()
assert sha256(data).hexdigest() == '{digest}'
Path('python{index}.txt').write_bytes(data)
print('NET={index};')
'@ | python -"""


def sequence(steps, https):
    # Only the fixture controls commands. No teacher or tool text is interpolated.
    position = waits = 0
    expected = None
    actions = ([0, 1] if https else []) + [None] * steps + ([2, 3] if https else [])
    marker = "周二"

    def reply(req):
        nonlocal position, expected, waits, marker
        last = req["input"][-1]
        if position and last.get("call_id") != expected:
            return answer("回包顺序不符。")
        output = str(last.get("output"))
        running = re.search(r"Script running with cell ID (\d+)", output)
        if position == 1 and running:
            waits += 1
            expected = f"call_wait_{waits}"
            return dict(type="function_call", id=f"fc_wait_{waits}", call_id=expected,
                        namespace="functions", name="wait",
                        arguments=json.dumps(dict(cell_id=running[1], yield_time_ms=60000)))
        if position and marker not in output:
            return answer("固定回包未取得预期的原生工具结果。")
        if position == 0:
            item = question(req)
            # The short and teacher-wait runs exercise the official yielded-cell
            # path. The long command run starts its first command directly.
            delay = 150000 if steps == 94 else 1000
            item["input"] = '// @exec: ' + json.dumps({"yield_time_ms": delay}) + '\n' + item["input"]
        elif position <= len(actions) and actions[position-1] is not None:
            index = actions[position-1]
            marker = f"NET={index};"
            params = dict(cmd=download(index), yield_time_ms=30000)
            item = code('// @exec: {"yield_time_ms": 45000}\ntext(await tools.exec_command(' +
                        json.dumps(params) + '))')
        elif position <= len(actions):
            step = position - (2 if https else 0)
            marker = f"STEP={step};"
            script = f"""from pathlib import Path
import time
n = {step}
f = Path('out/series.txt')
f.parent.mkdir(exist_ok=True)
if n == 1:
    assert not f.exists()
else:
    assert list(map(int, f.read_text().splitlines())) == [i*i for i in range(1, n)]
time.sleep(20)
with f.open('a') as stream:
    stream.write(str(n*n)+'\\n')
print(f'STEP={{n}};')
"""
            params = dict(cmd="@'\n" + script + "'@ | python -", yield_time_ms=30000)
            item = code('// @exec: {"yield_time_ms": 45000}\ntext(await tools.exec_command(' +
                        json.dumps(params) + '))')
        else:
            links = " ".join(f"[{name}]({name}.txt)" for name in
                             ("curl0", "python1", "curl2", "python3")) if https else ""
            return answer(f"已确认周二。等待调用 {waits} 次。[下载逐项平方表](out/series.txt)（合成验收，固定回包） {links}")
        expected = item["call_id"]
        position += 1
        return item

    return reply


class Loopback(Site):
    def post(self, action, payload):
        if action == "heartbeat" and self.metered:
            # Exercise the quota-enforcing API branch in an in-memory site.
            payload = dict(payload, demo=False)
        return super().post(action, payload)


if __name__ == "__main__":
    from automation.workbench_current_login import CurrentLogin
    site = Loopback(sys.argv[1], os.environ.pop("WORKBENCH_WORKER_KEY"), True)
    site.metered = sys.argv[3] == "https"
    stop = threading.Event()
    threading.Thread(target=watch_input, args=(stop,), daemon=True).start()
    steps = {"full": 94, "extended": 24, "short": 2}[sys.argv[2]]
    with fixture(sequence(steps, site.metered), local=True) as executor:
        if site.metered:
            from tests.workbench_native_preview import recorder
            executor.source = CurrentLogin.source
            executor.observe = recorder({"native_request_id": os.environ.pop("TEST_REQUEST")})
        sys.exit(run(site, executor, stop))
