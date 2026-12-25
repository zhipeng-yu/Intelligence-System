"""From the project root, run python -B -m tests.workbench_bench.stream_cost."""
import json
from pathlib import Path
from statistics import median
from time import perf_counter
from types import SimpleNamespace

from automation.workbench_activity import Activity


def run(count, interval):
    view = Activity(None, SimpleNamespace(progress=None))
    view.bind(None, Path.cwd())
    item = dict(id="cmd", type="commandExecution", command="python test.py")
    view.event("item/started", dict(item=item))
    lines = [f"{i:05} processed input successfully\n" for i in range(count)]
    start = perf_counter()
    for n, line in enumerate(lines, 1):
        view.output_delta(dict(itemId="cmd", delta=line))
        if n % interval == 0:
            assert json.loads(view.snapshot())["steps"][0]["output"] == "".join(lines[:n]).rstrip("\n")
    view.event("item/completed", dict(item=dict(item, exitCode=0)))
    assert json.loads(view.snapshot(final=True))["steps"][0]["output"] == "".join(lines)
    return (perf_counter() - start) * 1000


if __name__ == "__main__":
    run(10, 5)
    for count, interval in [(100, 10), (1200, 300)]:
        samples = [round(run(count, interval), 3) for _ in range(5)]
        print(count, "lines,", count // interval, "live snapshots plus final, ms", samples, median(samples))
