"""Private, one-connection transport between two official Codex processes.

App Server accepts ws:// for environment/add. Inside the IP-isolated
AppContainer, exec-server speaks the same messages over inherited stdio.
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import logging
import json
import queue
import secrets
import threading

from aiohttp import web, WSMsgType


MAX_FRAME = 64 * 1024 * 1024


@contextlib.contextmanager
def bridge(child):
    token = secrets.token_urlsafe(32)
    ready = queue.Queue()
    loop = asyncio.new_event_loop()
    connected = False

    async def handle(request):
        nonlocal connected
        if (connected or "Origin" in request.headers or
                not hmac.compare_digest(request.headers.get("Authorization", "").encode(),
                                        ("Bearer " + token).encode())):
            raise web.HTTPForbidden()
        connected = True
        ws = web.WebSocketResponse(max_msg_size=MAX_FRAME, compress=False)
        await ws.prepare(request)

        def read():
            try:
                while line := child.stdout.readline(MAX_FRAME + 1):
                    if len(line) > MAX_FRAME or not line.endswith(b"\n"):
                        break
                    future = asyncio.run_coroutine_threadsafe(ws.send_str(line.decode().rstrip("\n")), loop)
                    future.result()
            except Exception:
                pass
            finally:
                if not loop.is_closed():
                    with contextlib.suppress(RuntimeError):
                        loop.call_soon_threadsafe(lambda: asyncio.create_task(ws.close()))

        threading.Thread(target=read, daemon=True).start()
        try:
            async for frame in ws:
                if frame.type != WSMsgType.TEXT or "\n" in frame.data or "\r" in frame.data:
                    break
                message = json.loads(frame.data)
                if message.get("method") == "environmentConfig/read":
                    # Never source configuration or instructions from the untrusted executor.
                    await ws.send_json({"id": message["id"], "error": {"code": -32601, "message": "Unsupported"}})
                    continue
                if message.get("method") == "process/start":
                    from .workbench_container import prepare_process
                    message["params"] = prepare_process(child, message["params"])
                child.stdin.write(json.dumps(message, ensure_ascii=False).encode() + b"\n")
                child.stdin.flush()
        except (ConnectionError, OSError, ValueError):
            pass
        return ws

    async def serve():
        # No access logs, error bodies, token logging or external listener.
        app = web.Application(logger=logging.Logger("workbench-bridge", logging.CRITICAL + 1))
        app.router.add_get("/", handle)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", 0).start()
            ready.put(runner.addresses[0][1])
            await stop.wait()
        finally:
            await runner.cleanup()

    def run():
        try:
            loop.run_until_complete(serve())
        except Exception:
            ready.put(None)
        finally:
            loop.close()

    stop = asyncio.Event()
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        port = ready.get(timeout=10)
        if not port:
            raise OSError
        yield {"execServerUrl": f"ws://127.0.0.1:{port}/", "authBearerToken": token,
               "connectTimeoutMs": 10000}
    finally:
        if thread.is_alive():
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(stop.set)
        thread.join(timeout=2)
