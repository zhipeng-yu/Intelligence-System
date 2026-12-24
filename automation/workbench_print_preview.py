"""On-demand Office print previews. No Codex turn, tokens or thread involved."""
from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
import tempfile
import threading
import time


def export_pdf(source: Path, output: Path):
    """Open a private copy, export its native print layout and leave the original untouched."""
    import pythoncom
    from win32com.client import DispatchEx

    ext = source.suffix.lower()
    program = {".docx": "Word", ".xlsx": "Excel", ".pptx": "PowerPoint"}[ext]
    pythoncom.CoInitialize()
    app = document = None
    try:
        app = DispatchEx(program + ".Application")
        if ext == ".docx":
            app.DisplayAlerts = 0
            document = app.Documents.Open(str(source), ConfirmConversions=False, ReadOnly=True,
                                          AddToRecentFiles=False, Visible=False)
            document.ExportAsFixedFormat(str(output), 17)
        elif ext == ".xlsx":
            app.DisplayAlerts = False
            document = app.Workbooks.Open(str(source), UpdateLinks=0, ReadOnly=True, AddToMru=False)
            document.ExportAsFixedFormat(0, str(output))
        else:
            # PowerPoint may share a process with an open presentation.
            document = app.Presentations.Open(str(source), -1, 0, 0)
            document.SaveAs(str(output), 32)
    finally:
        if document is not None:
            with contextlib.suppress(Exception):
                if ext == ".pptx":
                    document.Close()
                else:
                    document.Close(False)
            document = None
        if app is not None and ext != ".pptx":
            with contextlib.suppress(Exception):
                app.Quit()
        app = None
        pythoncom.CoUninitialize()


def print_pages(source: Path):
    import pymupdf

    output = source.with_suffix(".pdf")
    export_pdf(source, output)
    with pymupdf.open(output) as pdf:
        if not pdf.page_count:
            raise ValueError("No printed pages")
        for page in pdf:
            scale = 1920 / max(page.rect.width, page.rect.height)
            yield page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), alpha=False).tobytes("png")


def process_preview(site, job, lease):
    """Renew independently while Office is busy paginating."""
    done = threading.Event()
    lease.office = True

    def send(action, body=b"{}", *, image=False):
        headers = {**lease.headers, "Content-Type": "image/png" if image else "application/json"}
        return lease.retry(lambda: site.request("office/" + action, body, headers,
                                                method="PUT" if image else "POST"))

    def renew():
        while not done.wait(20):
            try:
                started = time.monotonic()
                send("renew")
                lease.renewed = started
            except Exception:
                lease.lost.set()
                return

    timer = threading.Thread(target=renew, daemon=True)
    timer.start()
    pages = 0
    try:
        with tempfile.TemporaryDirectory(prefix="ledu-office-") as folder:
            source = Path(folder) / ("input" + Path(job["name"]).suffix.lower())
            with source.open("w+b") as stream:
                site.download(lease, job, stream)
            with contextlib.closing(print_pages(source)) as frames:
                for pages, png in enumerate(frames, 1):
                    send(f"page/{pages}", png, image=True)
    except Exception as error:
        pages = 0
        if not lease.cancelled():
            logging.warning("Office preview failed: %s", type(error).__name__)
    finally:
        done.set()
        timer.join()
    if not lease.cancelled():
        send("finish", json.dumps({"pages": pages}).encode())


def watch_office(site, stop, draining, lease_type):
    # The normal heartbeat advertises pending work. No empty polling loop
    # against D1 and no dependency on a vacant Codex lane.
    while not stop.is_set() and not draining.is_set():
        if not site.office.wait(0.25):
            continue
        site.office.clear()
        try:
            while not stop.is_set() and not draining.is_set():
                job = site.post("office/claim", {})["job"]
                if not job:
                    break
                process_preview(site, job, lease_type(job, stop))
        except Exception as error:
            if not stop.is_set():
                logging.warning("Office queue interrupted: %s", type(error).__name__)
