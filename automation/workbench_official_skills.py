"""Discover the read-only Office and PDF skills packaged with the signed runtime."""
from pathlib import Path

from .workbench_container import _runtime
from .workbench_execution import ExecutorOffline


# Select skill directories, not plugin roots: in particular the spreadsheet
# plugin also ships live Excel control, which belongs to the personal desktop.
_NAMES = ("documents:documents", "pdf:pdf", "presentations:Presentations", "spreadsheets:Spreadsheets")


def register(rpc, cli, root, *, allow_disabled=False):
    """Register and verify the factory catalog before starting or resuming a turn."""
    try:
        plugins = _runtime(cli).parent / "plugins/openai-primary-runtime/plugins"
        expected = {}
        for name in _NAMES:
            package = name.partition(":")[0]
            skill = plugins / package / "skills" / package / "SKILL.md"
            if skill.resolve(strict=True) != skill or not skill.is_file():
                raise ExecutorOffline
            expected[name] = skill

        # App Server supplies the normal skill catalog and reads the original
        # instructions. No prompt injection, cache copies or plugin activation.
        rpc.call("skills/extraRoots/set", extraRoots=[str(p.parent) for p in expected.values()])
        listing, = rpc.call("skills/list", cwds=[str(root)], forceReload=True)["data"]
        active = [s for s in listing["skills"] if not allow_disabled or s["enabled"] is not False]
        if Path(listing["cwd"]) != root or listing["errors"] or len(active) != len(expected):
            raise ExecutorOffline
        for item in active:
            if (item["enabled"] is not True or item.get("pluginId") or item.get("dependencies")
                    or expected.pop(item["name"]) != Path(item["path"])):
                raise ExecutorOffline
    except (KeyError, TypeError, ValueError, OSError):
        raise ExecutorOffline from None
