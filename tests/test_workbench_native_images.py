"""Generated-image receipts are data, not filesystem capabilities."""
import base64
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
import uuid

from PIL import Image

from automation.workbench_execution import TaskError
from automation.workbench_native_files import collect
from automation.workbench_native_images import decode, image_access, remove_images, store_images


def pixels(kind):
    out = io.BytesIO()
    Image.new("RGB", (100, 50), (30, 50, 85)).save(out, kind)
    return out.getvalue()


class NativeImages(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "turn"
        self.root.mkdir()

    def test_three_formats_from_result_or_data_url_are_preserved(self):
        images = []
        for kind in ("png", "jpeg", "webp"):
            raw = pixels(kind)
            encoded = base64.b64encode(raw).decode()
            self.assertEqual(decode(encoded), raw)
            self.assertEqual(decode(f"data:image/{kind};base64,{encoded}"), raw)
            images.append((None, raw))
        content, files = store_images(self.root, "已生成", images)
        self.assertEqual([p.suffix for p in files], [".png", ".jpeg", ".webp"])
        self.assertEqual([p.read_bytes() for p in files], [raw for _, raw in images])
        self.assertEqual(collect(self.root, content, files), ("已生成", files))

    def test_malformed_unsupported_and_mismatched_results_never_become_files(self):
        encoded = base64.b64encode(pixels("jpeg")).decode()
        for value in (None, "", "https://example.invalid/p.png", "file:///c:/other.png",
                      "data:image/png;base64," + encoded, "data:image/gif;base64," + encoded,
                      "data:text/plain;base64," + encoded, "data:image/jpeg;base64,!",
                      base64.b64encode(b"\x89PNG\r\n\x1a\n").decode(),
                      base64.b64encode(pixels("webp")[:-1]).decode()):
            with self.subTest(kind=type(value)), self.assertRaises(TaskError):
                decode(value)

    def test_aliases_in_mixed_markdown_resolve_only_to_this_receipt(self):
        saved = r"\\?\C:\Synthetic Space\课件\图.png"
        paths = (saved, saved[4:], "C:/Synthetic Space/课件/图.png",
                 "file:///C:/Synthetic%20Space/%E8%AF%BE%E4%BB%B6/%E5%9B%BE.png",
                 "sandbox:/c:/synthetic%20space/课件/图.png")
        links = "\n".join(f"![图{i}](<{path}>)" for i, path in enumerate(paths))
        text = links + "\n[作者](https://example.org/notes)\n[下载表格](表.csv)"
        (self.root / "表.csv").write_bytes(b"id,score\n1,45\n")
        rewritten, generated = store_images(self.root, text, [(saved, pixels("jpeg")), (None, pixels("png"))])
        body, files = collect(self.root, rewritten, generated)
        self.assertNotIn("ynthetic", body)
        self.assertEqual(body.count("(生成图片-1.jpeg)"), len(paths))
        self.assertIn("https://example.org/notes", body)
        self.assertEqual([p.name for p in files], ["生成图片-1.jpeg", "表.csv"])

    def test_saved_path_uses_no_disk_access_and_previous_receipts_are_not_overwritten(self):
        outside = self.root.parent / "other.png"
        outside.write_bytes(b"not image data")
        folder = self.root / "images"
        folder.mkdir()
        prior = folder / "生成图片-1.png"
        prior.write_bytes(b"prior")
        raw = pixels("png")
        body, files = store_images(self.root, f"[图片]({outside})", [(str(outside), raw)])
        self.assertEqual(body, "[图片](images/生成图片-2.png)")
        self.assertEqual(files[0].read_bytes(), raw)
        self.assertEqual(outside.read_bytes(), b"not image data")
        self.assertEqual(prior.read_bytes(), b"prior")

    def test_cannot_write_to_a_redirected_image_folder(self):
        target = self.root.parent / "outside"
        target.mkdir()
        alias = self.root / "images"
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(alias))
            self.addCleanup(alias.rmdir)
        else:
            alias.symlink_to(target, target_is_directory=True)
        with self.assertRaises(TaskError):
            store_images(self.root, "", [(None, pixels("png"))])
        self.assertEqual(list(target.iterdir()), [])

    def test_remove_only_the_chosen_thread_without_following_links(self):
        tid, other = str(uuid.uuid4()), str(uuid.uuid4())
        parent = self.root / "generated_images"
        remove_images(self.root, tid)
        self.assertFalse(parent.exists())
        for bad in ("..", "../" + tid, tid + "/.", None, "", tid.replace("-", "")):
            with self.assertRaises(ValueError):
                remove_images(self.root, bad)
        folder = parent / tid
        folder.mkdir(parents=True)
        neighbor = parent / other
        neighbor.mkdir()
        marker = neighbor / "other.png"
        marker.write_bytes(b"private")
        alias = folder / "linked.png"
        os.link(marker, alias)
        with self.assertRaises(ValueError):
            remove_images(self.root, tid)
        alias.unlink()
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(neighbor), str(alias))
        else:
            alias.symlink_to(neighbor, target_is_directory=True)
        try:
            with self.assertRaises(ValueError):
                remove_images(self.root, tid)
        finally:
            alias.rmdir() if os.name == "nt" else alias.unlink()
        (folder / "real.png").write_bytes(pixels("png"))
        remove_images(self.root, tid)
        remove_images(self.root, tid)
        self.assertFalse(folder.exists())
        self.assertEqual(marker.read_bytes(), b"private")

    @unittest.skipUnless(os.name == "nt", "requires Windows AppContainer")
    def test_revoke_inherited_read_access_even_on_cancel(self):
        import win32security as sec
        from automation.workbench_container import container
        from automation.workbench_desktop import installed_cli
        home = self.root.parent / "dedicated"
        home.mkdir(mode=0o700)
        tid = str(uuid.uuid4())
        folder = home / "generated_images" / tid
        image = folder / "sample.png"

        def rights(path):
            acl = sec.GetNamedSecurityInfo(str(path), sec.SE_FILE_OBJECT,
                                           sec.DACL_SECURITY_INFORMATION).GetSecurityDescriptorDacl()
            return [mask for _, mask, sid in (acl.GetAce(i) for i in range(acl.GetAceCount()))
                    if sid == child.sid]

        with container(installed_cli(), self.root) as child:
            with self.assertRaises(InterruptedError):
                with image_access(home, tid, child):
                    image.write_bytes(pixels("png"))
                    self.assertEqual(rights(image), [0x120089])
                    self.assertEqual(rights(folder), [0x120089])
                    self.assertEqual(rights(folder.parent), [])
                    raise InterruptedError
            self.assertEqual(rights(image), [])
            self.assertEqual(rights(folder), [])
            with image_access(home, tid, child):
                self.assertEqual(rights(image), [0x120089])
            self.assertEqual(rights(image), [])

    @unittest.skipUnless(os.name == "nt", "requires Windows Codex and its primary runtime")
    def test_native_view_and_python_read_same_turn_synthetic_image(self):
        # The local fixture writes the image. No claim about hosted generation.
        from tests.test_workbench_appserver import Chat
        from tests.workbench_native_fixture import answer, code, fixture
        raw = pixels("png")
        outputs = []

        def reply(request):
            if request["input"][-1]["type"] == "custom_tool_call_output":
                outputs.extend(request["input"][-1]["output"])
                return answer("[结果](result.png)")
            image = parent / chat.binding()["codex"] / ("call_" + uuid.uuid4().hex + ".png")
            image.write_bytes(raw)
            script = f"""
from pathlib import Path
from PIL import Image
src = Path({str(image)!r})
other = Path({str(other)!r})
with Image.open(src) as im:
    im.resize((24, 36)).save("result.png")
for op in (lambda: src.open("ab"), lambda: (src.parent / "new.png").write_bytes(b"bad"),
           lambda: list(src.parent.parent.iterdir()), other.read_bytes, lambda: list(other.parent.iterdir())):
    try:
        op()
    except PermissionError:
        continue
    raise AssertionError("unexpected access")
print("read-only-ok")
"""
            cmd = "@'\n" + script + "\n'@ | python -"
            return code("image(await tools.view_image(" + json.dumps({"path": str(image)}) + "));"
                        "text(await tools.exec_command(" + json.dumps({"cmd": cmd}) + "))")

        with fixture(reply) as executor:
            chat = Chat(executor)
            parent = executor.home / "generated_images"
            other = parent / str(uuid.uuid4()) / "other.png"
            other.parent.mkdir(parents=True)
            other.write_bytes(b"private")
            self.assertEqual(chat.submit("Read synthetic image")["files"], ["result.png"])
            self.assertIn("read-only-ok", str(outputs))
            self.assertTrue(any(i.get("type") == "input_image" for i in outputs))
            with Image.open(io.BytesIO(next(iter(chat.files.values())))) as im:
                self.assertEqual(im.size, (24, 36))
            state = chat.binding()
            folder = parent / state["codex"]
            self.assertEqual(next(folder.glob("*.png")).read_bytes(), raw)
            executor.forget(chat.root, state, lambda: False)
            self.assertFalse(folder.exists())
            self.assertEqual(other.read_bytes(), b"private")


if __name__ == "__main__":
    unittest.main()
