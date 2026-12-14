"""Check per-PDF controls across file changes and separate application processes."""

import subprocess
import sys
import tkinter as tk
from unittest.mock import Mock

import pymupdf
import pytest

from yeone_ocr import gui
from yeone_ocr import gui_hwpx_layout as layout
from yeone_ocr.state import clean_book_values, load_book_settings, save_book_settings


def test_strict_book_preferences():
    assert (
        clean_book_values(
            {
                "hwpx_auto_layout": 1,
                "hwpx_body_pt": 10.3,
                "hwpx_line_percent": 160.0,
                "hwpx_publication_review_colors": 0,
                "local_profile": "invalid",
                "local_columns": True,
                "local_line_verification": 2,
                "docx": True,
                "instruction": "private",
                "api_key": "not a real key",
            }
        )
        == {}
    )
    assert clean_book_values({"hwpx_body_pt": 9, "hwpx_line_percent": 200}) == {
        "hwpx_body_pt": 9,
        "hwpx_line_percent": 200,
    }


def test_pdf_options_and_restart(tmp_path):
    for name in ("first.pdf", "second.pdf", "third.pdf"):
        with pymupdf.open() as pdf:
            for _ in range(4):
                pdf.new_page()
            pdf.save(tmp_path / name)
    for action in ("save", "reopen"):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                "from pathlib import Path;import sys;from tests.test_gui_book_form import exercise; exercise(Path(sys.argv[1]),sys.argv[2])",
                str(tmp_path),
                action,
            ],
            timeout=60,
            check=False,
        )
        if result.returncode == 77:
            pytest.skip("Tk needs a graphical display")
        result.check_returncode()


def exercise(folder, action, capture=None):
    first, second, third = (str(folder / f"{book}.pdf") for book in ("first", "second", "third"))
    gui.CONFIG_PATH = folder / "config.json"
    if action == "save":
        gui.save_config({**gui.DEFAULTS, "hwpx_body_pt": 10.5, "hwpx_line_percent": 150})
        save_book_settings(gui.work_dir_for(second), {"pages": "1", "layout": "flow"}, create=True)
    gui.App.check_updates = lambda *args, **kwargs: None
    gui.App._fetch_fx = lambda self: None
    gui.missing_packages = list
    errors = []
    gui.messagebox.showerror = Mock()
    gui.messagebox.showinfo = Mock()
    gui.App.report_callback_exception = lambda self, *args: errors.append(args)
    style = gui.App._style

    def hidden(app):
        if sys.platform == "win32":
            app.attributes("-alpha", 0)
        style(app)

    gui.App._style = hidden
    try:
        app = gui.App()
    except tk.TclError as exc:
        if "display" in str(exc):
            sys.exit(77)
        raise

    def open_form():
        app.make_book_rule()
        win = app._rule_generation_dialog
        app.update()
        assert win.tabs.tab(win.tabs.select(), "text") == "판독·서식"
        assert win.form.controls[0].winfo_viewable()
        return win

    try:
        app.start = Mock()
        app.select_tab(0)
        if action == "save":
            app._use_pdf(first)
            win = open_form()
            if capture:
                capture(win)
            form = win.form
            assert form.typography.get() == layout.Publication(10.5, 150)
            form.layout.set(gui.LAYOUT_LABELS["page"])
            assert "--hwpx-publication" not in win._preview_options()
            assert app.layout_key() == "flow"
            form.toggle()
            assert form.layout.get() == gui.LAYOUT_LABELS["flow"]
            form.pages.set("2-3")
            form.offset.set("-1")
            form.typography.body.set("13")
            form.typography.line.set("181")
            form.ocr.controls["local_profile"].current(3)
            form.ocr.controls["local_columns"].current(2)
            form.ocr.controls["local_line_verification"].current(1)
            form.documents.controls["join_pages"].current(2)
            form.documents.controls["page_breaks"].current(2)
            form.documents.controls["docx"].current(1)
            win.pages.set("1,4")
            draft = win._preview_options()
            assert "--no-highlight" in draft and draft[draft.index("--hwpx-body-pt") + 1] == "13"
            assert "--no-join-pages" in draft and "--no-page-breaks" in draft and "--docx" in draft
            assert not app.v_pages.get() and layout.Publication.read(app).body == 10.5
            assert win.save_selection()
            assert not gui.messagebox.showerror.called
            app.update()
            assert win.pages.get() == "1,4"
            win.close()
            app._use_pdf(second)
            assert layout.Publication.read(app) == layout.Publication(10.5, 150)
            assert "--no-join-pages" not in app._build_opts()
            assert "--local-line-verification" not in app._strategy_opts()
            assert app.v_pages.get() == "1"
            app.b_layout_check.invoke()
            app.save_settings(quiet=True)
            assert not app.v_hwpx_auto_layout.get()
            app._use_pdf(third)
            assert app.v_hwpx_auto_layout.get()
            assert layout.Publication.read(app) == layout.Publication(10.5, 150)
            assert not app.v_pages.get()
            app._use_pdf(first)
            app.save_settings(quiet=True)
        else:
            assert app.pdf() == first
            assert not load_book_settings(gui.work_dir_for(second))["hwpx_auto_layout"]
        app.update()
        assert not errors, errors
        assert layout.Publication.read(app) == layout.Publication(13, 181)
        assert app.v_hwpx_auto_layout.get()
        assert app.v_pages.get() == "2-3" and app.v_off.get() == "-1"
        opts = app._build_opts()
        assert opts[opts.index("--hwpx-body-pt") + 1] == "13"
        assert opts[opts.index("--hwpx-line-percent") + 1] == "181"
        assert "--no-join-pages" in opts and "--no-page-breaks" in opts and "--docx" in opts
        strategy = app._strategy_opts()
        assert strategy[strategy.index("--local-profile") + 1] == "mixed"
        assert "--no-local-columns" in strategy and "--local-line-verification" in strategy
        saved = load_book_settings(gui.work_dir_for(first))
        assert "1,4" not in saved.values() and saved["pages"] == "2-3"
        defaults = gui.load_config()
        assert defaults["hwpx_auto_layout"] and defaults["hwpx_body_pt"] == 10.5
        assert defaults["local_profile"] == "traditional" and not defaults["docx"]
        win = open_form()
        assert win.pages.get() == ""
        assert win.form.layout.get() == gui.LAYOUT_LABELS["flow"]
        assert win.form.ocr.values()["local_profile"] == "mixed"
        assert win.form.typography.get() == layout.Publication(13, 181)
        win.form.pages.set("500")
        assert not win.save_selection() and gui.messagebox.showerror.called
        assert app.v_pages.get() == "2-3"
        win.form.pages.set("2")
        win.form.typography.body.set("14")
        win.form.ocr.controls["local_profile"].current(0)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(app, "_save_book", lambda **kwargs: False)
            assert not win.save_selection()
        assert layout.Publication.read(app).body == 13 and app.v_pages.get() == "2-3"
        assert app._strategy_opts() == strategy
        win.close()
        assert not app.start.called and not errors, errors
    finally:
        app.destroy()
