"""Use the installed desktop's Work prose section on local App Server turns."""
from functools import lru_cache
import json
import logging
import re
import struct


def _prose_sections(stream):
    # Electron ASAR header: two Pickle records, then packed file bytes.
    # Inspect only the desktop bootstrap next to the registered CLI. No JS
    # execution, bundled text in the repo, or lookup in a user workspace.
    _, size, _, length = struct.unpack("<4I", stream.read(16))
    directory = json.loads(stream.read(length))["files"][".vite"]["files"]["build"]["files"]
    for name, entry in directory.items():
        if not (name.startswith("early-bootstrap") and name.endswith(".js")):
            continue
        stream.seek(8 + size + int(entry["offset"]))
        chunk = stream.read(entry["size"])
        for match in re.finditer(rb"\bprose_detail:([\w$]+)\?([\w$]+):null", chunk):
            flag, variable = match.groups()
            if b"includeProseDetailLevelInstructions:" + flag + b"=" not in chunk:
                continue
            # A plain template literal only. Different copies of the desktop
            # builder may use different symbols, but must agree on the text.
            pattern = rb"(?:let |const |var |,)" + re.escape(variable) + rb"=`([^`]+)`"
            for value in re.findall(pattern, chunk):
                if b"${" not in value and b"\\" not in value:
                    yield value.decode("utf-8")


@lru_cache(maxsize=1)
def work_prose(cli):
    try:
        with cli.with_name("app.asar").open("rb") as stream:
            section, = set(_prose_sections(stream))
            if not section.lstrip().startswith("### Non-technical UI\n"):
                raise ValueError("Unexpected Work section")
            return section
    except (OSError, ValueError, KeyError, TypeError, AttributeError, struct.error, OverflowError):
        # A packaging change must not stop work or substitute a homemade prompt.
        logging.warning("未识别本机 Codex Work 表达指引，保留原生默认回复。请核对桌面版本。")
        return None


WEB_DELIVERY = (
    "网页交付说明：如有成品，请在本轮工作目录保存一份，在最终答复中用 "
    "[下载文件名](相对路径) 逐一链接。工作目录和已安装的依赖可跨轮复用，in 为网站附件区。"
    "视频可优先使用兼容网页播放的 H.264 MP4。若需展示浏览器操作，可把适合向本聊天公开且不含凭据的页面截图更新到 browser-preview.png。"
)


def work_context(cli):
    # Stable App Server context keys also cover pre-upgrade threads and forks.
    # A developerInstructions override on thread/resume misses existing history.
    prose = work_prose(cli)
    context = {"ledu.web.delivery": {"kind": "application", "value": WEB_DELIVERY}}
    if prose:
        context["codex.work.prose"] = {"kind": "application", "value": prose}
    return context
