"""Real venv, npm and local Chrome profile with signed Codex and loopback Responses."""
import time
import statistics

from tests.test_workbench_appserver import Chat
from tests.workbench_native_fixture import answer, fixture
from tests.workbench_bench.host_delivery import command

INSTALL = r"""python -m venv --without-pip .venv
if ($LASTEXITCODE) {exit 1}
npm.cmd install --prefix . --no-audit --no-fund --fetch-retries=1 playwright-core@1.56.1
if ($LASTEXITCODE) {exit 2}
@'
const {chromium}=require('playwright-core');
(async () => {
  const ctx=await chromium.launchPersistentContext('profile',{channel:'chrome',headless:true});
  try {
    const p=await ctx.newPage();
    await p.route('http://workbench.test/',r=>r.fulfill({contentType:'text/html',body:'<button>Sum</button>'}));
    await p.goto('http://workbench.test/');
    const old=Number(await p.evaluate(()=>localStorage.getItem('count')));
    if (old!==Number(process.argv[2])) throw Error('profile not restored');
    await p.getByRole('button').click();
    await p.evaluate(n=>localStorage.setItem('count',String(n+1)),old);
    console.log('PROFILE='+old+';');
  } finally { await ctx.close(); }
})();
'@ | Set-Content run.cjs -Encoding utf8
"""


def benchmark():
    starts = []

    def timed(_):
        starts.append(round(1000 * (time.perf_counter() - start)))
        return answer("ok")

    with fixture(timed, local=True) as host:
        chat = Chat(host)
        for i in range(6):
            start = time.perf_counter()
            chat.submit(str(i))
            assert chat.usage.snapshot()["tokens"] == 150
        print("First request ms", starts, "resume median", statistics.median(starts[1:]))


def verify():
    def reply(req):
        last = req["input"][-1]
        if last["type"] != "custom_tool_call_output":
            return command((INSTALL if not i else "") +
                           ".\\.venv\\Scripts\\python.exe -c \"import sys;print('VENV=',sys.prefix!=sys.base_prefix)\"\n"
                           f"node run.cjs {i}")
        output = str(last["output"])
        return answer("ok" if f"PROFILE={i};" in output and "VENV= True" in output else "failed")

    with fixture(reply, local=True) as host:
        chat = Chat(host)
        for i in range(3):
            if i == 2:
                host.idle.close()
                chat.restart()
            assert chat.submit("run")["content"] == "ok"
            binding = chat.binding()
            root = host.workspaces / chat.scope / binding["workspace"]
            assert all((root / p).exists() for p in
                       (".venv/pyvenv.cfg", "run.cjs", "node_modules/playwright-core", "profile"))
            server = host.idle.entries[chat.scope]
            if not i:
                initial, first = root, server
            else:
                assert root == initial and (server is first) == (i == 1)
            assert chat.usage.snapshot()["tokens"] == 300
            print("turn", i+1, "warm", server is first and bool(i), "verified", flush=True)
        host.forget(chat.root, binding, lambda: False)
        assert not root.exists()


if __name__ == "__main__":
    benchmark()
    verify()
