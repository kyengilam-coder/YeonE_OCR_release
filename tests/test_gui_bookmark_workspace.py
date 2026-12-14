"""Offline bookmark workspace test with a real HWPX and PDF outline."""

import json
import subprocess
import sys
import time
import tkinter as tk
from pathlib import Path
from unittest.mock import Mock

import pymupdf
import pytest
from hwpx.document import HwpxDocument


def test_bookmark_workspace(tmp_path):
    # Isolate Tk's interpreter, event queue and file preferences from other GUI tests.
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            "from tests.test_gui_bookmark_workspace import exercise; import sys; exercise(sys.argv[1])",
            str(tmp_path),
        ],
        timeout=60,
        check=False,
    )
    if result.returncode == 77:
        pytest.skip("Tk requires a display")
    result.check_returncode()


def _book(folder):
    pdf, hwpx = folder / "本草圖譜.pdf", folder / "本草圖譜.hwpx"
    titles = ["草部", "人參", "黃芪", "甘草", "白朮", "當歸", "白芍"]
    with pymupdf.open() as doc, HwpxDocument.new() as book:
        for i, name in enumerate(titles):
            doc.new_page()
            doc.new_page()
            book.add_heading(name, level=1 if i == 0 else 2)
            book.add_paragraph("第一卷 " + name, para_pr_id_ref=0, style_id_ref=0, inherit_style=False)
        doc.set_toc([[1 if i == 0 else 2, name, 2 * i + 1] for i, name in enumerate(titles)])
        doc.save(pdf)
        book.save_to_path(str(hwpx))
    return pdf, hwpx


def exercise(directory, capture=None):
    from yeone_ocr import gui

    folder = Path(directory)
    pdf, hwpx = _book(folder)
    original = hwpx.read_bytes()
    gui.CONFIG_PATH = folder / "config.json"
    gui.CONFIG_PATH.write_text(json.dumps({"auto_update": False, "simple_view": True}), encoding="utf8")
    gui.App.check_updates = Mock()
    gui.App._fetch_fx = Mock()
    gui.missing_packages = list
    gui.App._prepare_env = Mock(return_value=True)
    gui.App.start = Mock()
    gui.App.refresh_plans = Mock()
    gui.messagebox.showinfo = Mock()
    gui.messagebox.showerror = Mock()
    if not capture and sys.platform == "win32":
        style = gui.App._style

        def hidden(app):
            app.attributes("-alpha", 0)
            style(app)

        gui.App._style = hidden
    errors = []
    gui.App.report_callback_exception = lambda _, *args: errors.append(args)
    try:
        app = gui.App()
    except tk.TclError as exc:
        if "display" in str(exc):
            sys.exit(77)
        raise

    def settle(name):
        app.update()
        if capture:
            capture(app, name)
        assert not errors, errors

    try:
        if not capture:
            app.withdraw()
        app.select_tab(1)
        settle("empty")
        assert app.b_cindex.instate(["disabled"])
        assert app.b_capply.instate(["disabled"])
        assert app.b_copen.instate(["disabled"])
        app._input_vars[0]["pdf"].set(str(pdf))
        app.v_hwpx.set(str(hwpx))
        settle("paired")
        assert not app.v_pdf2.get()
        assert pdf.name in app.l_collate_source.cget("text")
        assert not app.b_cindex.instate(["disabled"])
        app.v_pdf2.set(str(pdf))
        assert not app.b_copen.instate(["disabled"])
        entry = next(w for w in app._lock_entries if w.winfo_class() == "TEntry" and w.get() == hwpx.name)
        entry.event_generate("<FocusIn>")
        assert entry.get() == str(hwpx)
        entry.event_generate("<FocusOut>")
        assert entry.get() == hwpx.name and app.v_hwpx.get() == str(hwpx)
        app.b_cindex.invoke()
        deadline = time.monotonic() + 12
        while app.v_cstat.get() == "색인 중…" and time.monotonic() < deadline:
            app.update()
            time.sleep(0.02)
        assert len(app.collate_rows) == 7, (app.v_cstat.get(), errors)
        assert app.ctable.master.winfo_manager() == "grid"
        assert app._bookmark_search.winfo_manager() == "pack"
        assert app._cedit_btns[0].instate(["disabled"])
        app.ctable.selection_set("2")
        settle("selected")
        assert "人參" in app.v_cselection.get()
        assert all(not b.instate(["disabled"]) for b in [*app._csec_btns, *app._cview_btns, *app._cedit_btns])
        assert not app.l_csnippet.winfo_manager()
        app.b_cdetails.invoke()
        app.b_collate_criteria.invoke()
        app.b_collate_tools.invoke()
        settle("expanded")
        assert app.l_csnippet.winfo_manager() == "grid"
        assert "人參" in app.v_csnippet.get()
        assert app._cview_btns[-1].master.winfo_manager() == "grid"
        app.b_collate_tools.invoke()
        app.b_collate_criteria.invoke()
        app.b_cdetails.invoke()
        app.set_simple_view(False, save=False)
        assert app.l_csnippet.winfo_manager() == "grid"
        assert app._cview_btns[-1].master.winfo_manager() == "grid"
        app.b_collate_tools.invoke()
        app.set_simple_view(True, save=False)
        assert not app.l_csnippet.winfo_manager()
        app.set_simple_view(False, save=False)
        assert not app._cview_btns[-1].master.winfo_manager()
        app.set_simple_view(True, save=False)
        app._two_col = False
        app._place_cards()
        settle("compact")
        assert app.ctable.selection() == ("2",)
        assert not app._cview_btns[-1].master.winfo_manager()
        app._set_running(True, "collate")
        try:
            settle("running")
            assert app.b_capply.instate(["disabled"])
            assert app.b_cindex.instate(["disabled"])
            assert app.b_stop2.winfo_manager() == "grid"
            assert entry.instate(["disabled"])
            assert app.b_cclean.instate(["disabled"])
            assert not app.b_copen.instate(["disabled"])
            assert all(b.instate(["disabled"]) for b in app._csec_btns)
        finally:
            app._set_running(False)
        assert entry.instate(["!disabled", "readonly"])
        app.v_find.set("甘草")
        settle("filtered")
        assert app.ctable.get_children() == ("4",)
        assert all(b.instate(["disabled"]) for b in app._csec_btns)
        app.v_hwpx.set("")
        settle("reset")
        assert not app.ctable.master.winfo_manager()
        assert not app._bookmark_search.winfo_manager()
        assert not app.collate_rows and not app.v_find.get()
        assert app.b_capply.instate(["disabled"])
        gui.App.start.assert_not_called()
        assert hwpx.read_bytes() == original
    finally:
        app.destroy()
