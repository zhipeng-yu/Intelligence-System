"""Synthetic stdio MCP and Responses server. Record method names, never RPC payloads."""
import json
import sys
import io
from unittest.mock import Mock, patch
from automation.workbench_appserver import Rpc
from tests.test_workbench_appserver import Chat, uid
from tests.workbench_native_fixture import fixture, code, answer


def exercise():
    observed = []
    respond = Rpc.respond
    def dispatch(rpc, event):
        observed.append(event["method"])
        return respond(rpc, event)

    def reply(req):
        last = req["input"][-1]
        if last["type"] == "custom_tool_call_output":
            assert "COMMAND_OK" in str(last["output"])
            assert "MCP_OK" in str(last["output"])
            return answer("server declined" if "FORM_DECLINED" in str(last["output"]) else "form not declined")
        return code("""text(await tools.exec_command({cmd:"Set-Content probe.txt COMMAND_OK; Get-Content probe.txt"}))
text(await tools.mcp__sample__test({}))""")

    def poll(query):
        return {"answers": ["blue"]} if query["questions"] else {}

    with fixture(reply, local=True) as host, patch.object(Rpc, "respond", dispatch):
        server = host.server_home / "sample.py"
        server.write_text("""import json, sys
for line in sys.stdin:
    req = json.loads(line)
    if "id" not in req:
        continue
    result = {}
    if req["method"] == "initialize":
        result = dict(protocolVersion=req["params"]["protocolVersion"], capabilities={"tools": {}},
                      serverInfo=dict(name="sample", version="1"))
    elif req["method"] == "tools/list":
        result = dict(tools=[dict(name="test", description="Choose colour",
                      inputSchema=dict(type="object", properties={}))])
    elif req["method"] == "tools/call":
        schema = dict(type="object", properties={"colour":{"type":"string","enum":["blue","green"]}},required=["colour"])
        print(json.dumps(dict(jsonrpc="2.0", id="ask", method="elicitation/create",
            params=dict(mode="form",message="Choose colour",requestedSchema=schema))), flush=True)
        while True:
            message = json.loads(sys.stdin.readline())
            if message.get("id") == "ask":
                break
        declined = (message.get("result") or {}).get("action") == "decline"
        result = dict(content=[dict(type="text", text="MCP_OK FORM_DECLINED" if declined else "MCP_OK")])
    print(json.dumps(dict(jsonrpc="2.0", id=req["id"], result=result)), flush=True)
""", encoding="utf8")
        (host.server_home / "config.toml").write_text(
            f"[mcp_servers.sample]\ncommand={json.dumps(sys.executable)}\nargs=[{json.dumps(str(server))}]\n",
            encoding="utf8")
        chat = Chat(host)
        result = chat.submit("Check MCP", poll_question=poll)
        print("Client requests", observed, "MCP form", result["content"])
        assert not observed and result["content"] == "server declined", "Review new App Server client requests"


def image_input():
    """Compare a real localImage request with the processor, without a model."""
    import base64
    import hashlib
    from PIL import Image
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from automation.workbench_usage import Usage
    from automation.workbench_tools import History

    def reply(req):
        images = [p["image_url"] for m in req["input"] if m.get("role") == "user"
                  for p in m["content"] if p.get("type") == "input_image"]
        for url in images:
            with Image.open(io.BytesIO(base64.b64decode(url.split(",")[1]))) as image:
                print("App Server emitted", image.format, image.size)
        return answer(" ".join(hashlib.sha256(base64.b64decode(i.split(",")[1])).hexdigest()
                               for i in images) or "none")

    with fixture(reply, local=True) as host:
        chat = Chat(host)
        with TemporaryDirectory(dir=chat.root) as folder:
            root = Path(folder)
            (root / "out").mkdir()
            data = io.BytesIO()
            Image.new("RGB", (8100, 4000), "green").save(data, "PNG")
            raw = data.getvalue()
            source = root / "sample.png"
            source.write_bytes(raw)

            def direct(rpc, inline=False):
                tid, env = rpc.open(None, root, host.server_home, host.provider, "gpt-6.2-sol", "medium", None)
                items = [dict(type="text", text="input", text_elements=[]),
                         dict(type="localImage", path=str(source), detail="original")]
                if inline:
                    items[-1] = dict(type="image",url="data:image/png;base64,"+base64.b64encode(raw).decode("ascii"), detail="original")
                return rpc.run(tid, env, items, "gpt-6.2-sol", "medium", 0, Usage(), None, None, {}, lambda: None)[0]
            digest = host.rpc(root, lambda: False, direct)
            print("32.4 MP direct input hash equals source", digest == hashlib.sha256(raw).hexdigest())
            inline = host.rpc(root, lambda: False, lambda rpc: direct(rpc, True))
            print("32.4 MP inline hash equals source",inline == hashlib.sha256(raw).hexdigest())
            assert digest != "none"
            job_id = uid()
            upload = dict(id=uid(), name="source.png", mime="image/png", size=len(raw))
            rows = [dict(id=job_id+"-user",role="user",content="input",files=[upload])]
            history = History(rows, None, None, lambda _,stream: stream.write(raw))
            job = dict(thread_id=chat.thread, id=job_id, native_scope=chat.scope, native_files=1, messages=rows)
            result = host.execute(root, [dict(rows[0],files=[])], lambda: False, model="gpt-6.2-sol",
                                  effort="medium", history=history, usage=Usage(), progress=None, job=job,
                                  verify=lambda: None, check=lambda entry, **flags: dict(keep=[entry["job_id"]]))
            assert result["content"] == digest == inline
            original = host.workspaces / chat.scope / chat.binding()["workspace"] / "in/000001.png"
            assert original.read_bytes() == raw
            print("32.4 MP processor and direct localImage match")


def transport():
    # Exercise the actual reader at both former byte thresholds, synthesizing
    # one frame at a time without allocating a half-gigabyte transcript.
    rpc = Rpc(Mock(), lambda: False, sequence=1)
    sizes = [97] + [8] * 52
    for size in sizes:
        rpc.child.stdout = io.BytesIO(b'{"method":"sample"}'.ljust(size*1024*1024-1) + b"\n")
        assert rpc.read()["method"] == "sample"
    print("RPC frames", len(sizes), "max MiB", max(sizes), "total MiB", sum(sizes))


if __name__ == "__main__":
    exercise()
    image_input()
    transport()
