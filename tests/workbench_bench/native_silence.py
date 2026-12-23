"""Exercise the real, otherwise quiet App/Exec server connection for over two minutes."""
import json
import sys
import time
from unittest.mock import patch

from automation.workbench_appserver import PROBE_AFTER, PROBE_GRACE, PROBE_ID, Rpc
from automation.workbench_execution import TaskError
from automation.workbench_native_session import UNRESPONSIVE
from tests.test_workbench_appserver import Chat
from tests.workbench_native_fixture import answer, fixture


def main():
    drop = sys.argv[1:] == ["--drop-probe"]
    assert drop or not sys.argv[1:]
    requests = []
    sent = []
    send = Rpc.send

    def observe(rpc, message):
        if message.get("id") == PROBE_ID:
            sent.append(time.monotonic())
            if drop:
                return  # fault injection: transport loses this probe
        return send(rpc, message)

    def quiet(_):
        requests.append(time.monotonic())
        time.sleep(135)
        return answer("ok")

    with fixture(quiet) as executor, patch.object(Rpc, "send", observe):
        chat = Chat(executor)
        try:
            reply = chat.submit("等待本地固定回包")
        except TaskError as exc:
            elapsed = time.monotonic() - requests[0]
            assert drop and str(exc) == UNRESPONSIVE
            assert len(requests) == len(sent) == 1
            assert PROBE_AFTER + PROBE_GRACE - 1 <= elapsed < 135
            assert chat.usage.snapshot()["tokens"] == chat.binding()["total"] == 0
            print(json.dumps(dict(requests=1, seconds=round(elapsed, 2), tokens=0,
                                  droppedProbe=round(sent[0] - requests[0], 2), interrupted=True)))
            return
        assert not drop and reply["content"] == "ok"
        elapsed = time.monotonic() - requests[0]
        assert len(requests) == 1 and elapsed >= 135
        assert len(sent) >= 2
        assert chat.usage.snapshot() == dict(tokens=150, images=0, complete=True)
        print(json.dumps(dict(requests=len(requests), seconds=round(elapsed, 2), tokens=150,
                              probes=[round(t - requests[0], 2) for t in sent])))


if __name__ == "__main__":
    main()
