"""Synthetic on-disk workspace handoff after all processes have exited."""
import os
from pathlib import Path
import tempfile
import unittest

from automation.workbench_execution import Cancelled
from automation.workbench_workspace import restore, save_workspace


def running():
    return False


class Workspaces(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / "turn"
        self.root.mkdir()
        self.saved = self.base / "saved"

    def junction(self, target, link):
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(link))
            self.addCleanup(link.rmdir)
        else:
            link.symlink_to(target, target_is_directory=True)

    def test_intermediate_files_and_scripts_survive_two_restores_without_shared_writes(self):
        files = {"src/生成.py": b"print('v1')", "preview/page1.png": b"pixels",
                 "output/first.txt": b"version one", ".notes": b"notes", "data": b""}
        for name, data in files.items():
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        self.saved.mkdir()
        save_workspace(self.root, self.saved, running)
        next_turn = self.base / "next"
        baseline = restore(self.saved, next_turn, running)
        self.assertEqual(set(baseline), set(map(Path, files)))
        for name, data in files.items():
            self.assertEqual((next_turn / name).read_bytes(), data)
            self.assertEqual((next_turn / name).stat().st_nlink, 1)
        (next_turn / "src/生成.py").write_bytes(b"print('v2')")
        (next_turn / "preview/page1.png").unlink()
        updated = self.base / "new"
        save_workspace(next_turn, updated, running)
        third = self.base / "third"
        restore(updated, third, running)
        self.assertEqual((third / "src/生成.py").read_bytes(), b"print('v2')")
        self.assertFalse((third / "preview/page1.png").exists())
        self.assertEqual((self.saved / "preview/page1.png").read_bytes(), b"pixels")
        self.assertEqual((self.root / "src/生成.py").read_bytes(), b"print('v1')")

    def test_no_old_inputs_runtime_or_discovered_configuration(self):
        excluded = ["in/000001.txt", ".runtime/sessions/data", ".codex/config.toml",
                    ".agents/skills/demo/SKILL.md", ".git/config", "auth.json",
                    "nested/AGENTS.md", "Agents.Override.md", "sitecustomize.py", ".env.local"]
        for name in excluded:
            path = self.root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(b"synthetic")
        save_workspace(self.root, self.saved, running)
        self.assertFalse(any((self.saved / name).exists() for name in excluded))
        # Even an old snapshot cannot inject instructions or replace fresh inputs.
        (self.saved / "AGENTS.md").write_bytes(b"synthetic")
        (self.saved / "in").mkdir()
        (self.saved / "in/000001.txt").write_bytes(b"previous")
        fresh = self.base / "fresh"
        (fresh / "in").mkdir(parents=True)
        (fresh / "in/000001.txt").write_bytes(b"current")
        self.assertEqual(restore(self.saved, fresh, running), set())
        self.assertEqual((fresh / "in/000001.txt").read_bytes(), b"current")
        self.assertFalse((fresh / "AGENTS.md").exists())

    def test_source_reparse_point_and_hardlink_are_rejected_both_directions(self):
        other = self.base / "other"
        other.mkdir()
        (other / "file").write_bytes(b"test")
        for operation in (restore, save_workspace):
            for kind in ("hard", "junction"):
                with self.subTest(operation=operation.__name__, kind=kind):
                    case = self.root / (operation.__name__ + kind)
                    case.mkdir()
                    link = case / "redirect"
                    if kind == "hard":
                        os.link(other / "file", link)
                    else:
                        self.junction(other, link)
                    destination = self.base / case.name
                    with self.assertRaises(ValueError):
                        operation(case, destination, running)
                    self.assertFalse((destination / "redirect").exists())

    def test_existing_snapshot_overlap_and_redirected_destinations_are_never_overwritten(self):
        (self.root / "result.txt").write_bytes(b"new")
        self.saved.mkdir()
        (self.saved / "result.txt").write_bytes(b"old")
        redirected = self.base / "redirected"
        self.junction(self.saved, redirected)
        for target in (self.saved, redirected, self.root, self.root / "inside"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                save_workspace(self.root, target, running)
        self.assertEqual((self.saved / "result.txt").read_bytes(), b"old")

    def test_cancellation_stops_a_large_copy(self):
        data = b"w" * 3_000_000
        (self.root / "large").write_bytes(data)
        calls = iter([False, False, False, True])
        with self.assertRaises(Cancelled):
            save_workspace(self.root, self.saved, lambda: next(calls))
        self.assertLess((self.saved / "large").stat().st_size, len(data))
        self.assertEqual((self.root / "large").read_bytes(), data)

    @unittest.skipUnless(os.name == "nt", "requires the official Windows exec-server")
    def test_two_lpac_executors_read_and_revise_nested_files_without_input_writes(self):
        from automation.workbench_container import container
        from automation.workbench_desktop import installed_cli
        from tests.test_workbench_container import WindowsExecutor

        cli = installed_cli()
        (self.root / "run.py").write_text("""
from pathlib import Path
source = Path("in/value.txt")
value = source.read_text()
for path in (source, source.with_name("new.txt")):
    try:
        path.write_text("unexpected")
    except PermissionError:
        continue
    raise AssertionError("input folder writable")
nested = Path("scripts/nested")
if value == "first":
    nested.mkdir(parents=True)
    (nested / "draft.txt").write_text("first")
else:
    draft = nested / "draft.txt"
    assert draft.read_text() == "first"
    draft.write_text(value)
    (nested / "result.txt").write_text(draft.read_text() + " verified")
""", encoding="utf8")
        second = self.base / "second"
        second.mkdir()
        for root, value in ((self.root, "first"), (second, "second")):
            (root / "in").mkdir(mode=0o700)
            (root / "in/value.txt").write_text(value)
            if root == second:
                restore(self.saved, root, running)
            with container(cli, root) as child:
                WindowsExecutor._run(self, child, "python run.py; exit $LASTEXITCODE", root)
            self.assertEqual((root / "in/value.txt").read_text(), value)
            self.assertFalse((root / "in/new.txt").exists())
            self.assertEqual((root / "scripts/nested/draft.txt").read_text(), value)
            if root == self.root:
                save_workspace(root, self.saved, running)
        self.assertEqual((self.saved / "scripts/nested/draft.txt").read_text(), "first")
        self.assertEqual((second / "scripts/nested/result.txt").read_text(), "second verified")


if __name__ == "__main__":
    unittest.main()
