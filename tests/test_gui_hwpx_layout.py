"""Exercise the actual Tk controls without launching any OCR or model worker."""
import subprocess
import sys
import time
from pathlib import Path
from tkinter import TclError, Text, ttk
from unittest.mock import Mock

import pymupdf
import pytest

from tests._hwpx_fixtures import rec, text_region
from yeone_ocr import cli, gui, gui_document_actions, gui_hwpx_layout as layout
from yeone_ocr.state import Work


@pytest.mark.parametrize("spec", ["", "0", "1-7", "9-8", "2-", "1,,3", "1-5,7,8", "2,11"])
def test_explicit_samples_never_expand_to_all_pages(spec):
    with pytest.raises(ValueError):
        layout.representative_pages(spec, set(range(1, 11)))


def _children(widget):
    for child in widget.winfo_children():
        yield child
        yield from _children(child)


def test_ocr_and_export_buttons(tmp_path):
    # Isolate the real Tcl application from other GUI tests and their idle timers.
    run = subprocess.run([sys.executable, "-c",
        "from tests.test_gui_hwpx_layout import exercise, Path, sys; exercise(Path(sys.argv[1]))",
        str(tmp_path)], timeout=45)
    if run.returncode == 77:
        pytest.skip("Tk needs a graphical display")
    run.check_returncode()


def exercise(tmp_path):
    with pytest.MonkeyPatch.context() as monkeypatch:
        _exercise(tmp_path, monkeypatch)


def _exercise(tmp_path, monkeypatch):
    source = tmp_path / "테스트.pdf"
    with pymupdf.open() as pdf:
        for _ in range(4):
            pdf.new_page()
        pdf.save(source)
    config = tmp_path / "config.json"
    monkeypatch.setattr(gui, "CONFIG_PATH", config)
    monkeypatch.setattr(gui.App, "check_updates", lambda *args, **kwargs: None)
    style = gui.App._style

    def hidden(app):
        if sys.platform == "win32":
            app.attributes("-alpha", 0)
        style(app)

    monkeypatch.setattr(gui.App, "_style", hidden)
    monkeypatch.setattr(gui.App, "_fetch_fx", lambda self: None)
    monkeypatch.setattr(gui, "missing_packages", lambda: [])
    try:
        window = gui.App()
    except TclError as exc:
        if "display" not in str(exc):
            raise
        sys.exit(77)
    try:
        assert window._simple()
        window.update()
        assert [int(t.cget("value")) for t in window._tab_bar.pack_slaves()] == [0, 2, 1]
        assert window.b_welcome_pdf.winfo_viewable()
        assert window.bind("<Control-o>") and window.bind("<Alt-m>")
        with pytest.MonkeyPatch.context() as actions:
            editor = Mock()
            actions.setattr(gui_document_actions, "open_ai_document_editor", editor)
            window.workspace_shortcuts[2].invoke()
            editor.assert_called_once_with(window)
            for i, tab in enumerate((2, 1)):
                window.workspace_shortcuts[i].invoke()
                assert window._selected_tab == tab
                window.select_tab(0)
        for loaded in (False, True):
            if loaded:
                window._use_pdf(str(source))
                window._sync_run_card()
                window._sync_book_card(0)
                window.update()
                assert not window.b_welcome_pdf.winfo_viewable()
                with pytest.MonkeyPatch.context() as menus:
                    menus.setattr(gui.tk.Menu, "tk_popup", Mock())
                    window._post_menu()
                    menu = window._menu
                    menu.nametowidget(menu.entrycget("도움말", "menu")).invoke("빠른 시작")
                    window.update()
                    assert window.b_welcome_pdf.winfo_viewable() and window.b_quick_close.winfo_viewable()
                    assert window._book_cards[0]["title"].winfo_viewable()
                    window.b_quick_close.invoke()
                    window.update()
                    assert not window.b_welcome_pdf.winfo_viewable() and window.pdf() == str(source)
            for simple in (True, False):
                window.set_simple_view(simple, save=False)
                window.update()
                assert bool(window._defaults_panel.winfo_viewable()) == (simple and not loaded)
                assert bool(window.b_welcome_pdf.winfo_viewable()) == (simple and not loaded)
                assert bool(window.b_run.winfo_viewable()) == (loaded or not simple)
                assert not window.b_stop.winfo_viewable()
                if loaded:
                    assert window.b_open_pdf.winfo_viewable() and window.b_ai_editor.winfo_viewable()
                    assert window.b_run_pdf.grid_info()["row"] == window.b_hwpx_export.grid_info()["row"]
                    assert window.b_run_pdf.winfo_rootx() > window.b_hwpx_export.winfo_rootx()
                assert window.v_layout_active.get()
                assert window.b_look_edition.cget("text") == "새 책처럼 편집" and window.v_layout_look.get() == "edition"
                visible = loaded or not simple
                assert bool(window.b_look_edition.winfo_viewable()) == visible
                assert bool(window.b_look_source.winfo_viewable()) == visible
                assert bool(window.b_layout_tools.winfo_viewable()) == visible
                if loaded and simple:
                    assert not window.b_layout_ai.winfo_viewable()
                    assert not window.b_edit_repair.winfo_viewable()
                    window.b_layout_tools.invoke()
                    window.update()
                    assert window.b_edit_repair.winfo_viewable()
                for control in (window.b_layout_check, window.b_layout_format, window.b_layout_ai):
                    assert bool(control.winfo_viewable()) == visible
                    if visible:
                        assert control.winfo_width() >= control.winfo_reqwidth()
                    assert control.instate(["!disabled"]) == (loaded or control is window.b_layout_format)
        _groups(window, source)
        window.withdraw()
        monkeypatch.setattr(window, "_prepare_env", lambda: True)
        monkeypatch.setattr(window, "start", Mock())
        _local_and_export(window)
        window.v_template.set("")
        with pytest.MonkeyPatch.context() as child:
            error = Mock()
            child.setattr(layout.messagebox, "showerror", error)
            child.setattr(window, "_build_opts", lambda: ["--split", "5"])
            layout.request_layout(window)
            assert error.called and "나눠" in error.call_args.args[1]
        window.start.reset_mock()
        for reuse in (True, False):
            window.v_hwpx_auto_layout.set(True)
            window._sync_run_card()
            with pytest.MonkeyPatch.context() as child:
                _ai_run(window, child, reuse)
            window.start.reset_mock()
    finally:
        window.destroy()


def _groups(window, source):
    window.set_simple_view(True, save=False)
    window.update()
    assert window.b_layout_ai.winfo_viewable()  # Previous compact view was expanded
    assert not window.b_open_review.winfo_viewable()
    assert not window.nb.winfo_viewable()
    window.b_review_tools.invoke()
    window.b_progress_tools.invoke()
    window._nb_tabs[1].invoke()
    window.update()
    assert window.nb.winfo_viewable() and window.nb.index("current") == 1
    assert window.b_open_review.winfo_viewable() and window._band.winfo_viewable()
    window.select_tab(2)
    window._use_pdf(str(source))
    window.v_pages.set("2,4")
    window.update()
    assert window.b_run.cget("text") == "선택한 쪽 OCR 시작"
    assert window._pages() == ["--pages", "2,4"]
    assert not window.b_open_review.winfo_viewable() and not window.nb.winfo_viewable()
    assert not window.b_layout_tools.winfo_viewable() and not window.b_layout_check.winfo_viewable()
    assert window.b_hwpx_export.cget("text") == "HWPX로 출력"
    window.select_tab(0)
    window.update()
    assert window.nb.winfo_viewable() and window.b_open_review.winfo_viewable()
    for button in (window.b_review_tools, window.b_layout_tools, window.b_log_toggle, window.b_progress_tools):
        button.invoke()
    window.update()
    assert not window.nb.winfo_viewable() and not window.b_layout_ai.winfo_viewable()
    assert not window.b_open_review.winfo_viewable() and not window._band.winfo_viewable()
    assert window.pdf() == str(source) and not window.v_pages.get()
    window.set_simple_view(False, save=False)
    window.update()


def _local_and_export(app):
    assert app.layout_key() == "flow" and app.v_layout_active.get()
    assert app.b_layout_check.winfo_manager() == app.b_layout_ai.winfo_manager() == "pack"
    assert app.b_layout_check.instate(["!disabled"])
    app.b_run.invoke()
    args = app.start.call_args.args[0]
    parsed = cli.build_parser().parse_args(args)
    assert parsed.hwpx_auto_layout and parsed.hwpx_layout_ai is None and not parsed.hwpx_layout_pages
    assert parsed.hwpx_publication and (parsed.hwpx_body_pt, parsed.hwpx_line_percent) == (11.5, 165)
    assert parsed.no_highlight and app.v_hl.get() and parsed.hwpx_review_colors
    assert args.count("--no-highlight") == 1
    _publication_dialog(app)
    assert args[0] == "run" and args.count("--hwpx-auto-layout") == 1
    assert "--hwpx-layout-ai" not in args and "--hwpx-layout-pages" not in args
    work = Work(app.pdf(), app.work())
    work.save_record(1, rec(1, [text_region("body", ["기존 판독"])]))
    app.b_hwpx_export.invoke()
    dialog, until = app.grab_current(), time.time() + 20
    while str(dialog.b_make.cget("state")) == "disabled" and time.time() < until:
        app.update(); time.sleep(.02)
    dialog.b_make.invoke()
    args = app.start.call_args.args[0]
    assert args[0] == "build" and "--reuse-records" in args and "--hwpx-auto-layout" in args
    parsed = cli.build_parser().parse_args(args)
    assert parsed.hwpx_publication and (parsed.hwpx_body_pt, parsed.hwpx_line_percent) == (12.5, 171)
    assert not parsed.no_highlight and app.v_hl.get()
    app._hwpx_output_rules = {"hwpx_review_colors": False}
    assert "--no-highlight" in app._build_opts() and "--hwpx-no-review-colors" in app._build_opts()
    app._hwpx_output_rules = {}
    assert "--hwpx-layout-ai" not in args
    app.b_layout_check.invoke()
    app.save_settings(quiet=True)
    assert not app.v_layout_active.get() and app.cfg["hwpx_auto_layout"]
    assert not gui.load_book_settings(app.work())["hwpx_auto_layout"]
    gui_document_actions.export_records(app, folder=work.dir)
    plain = app.start.call_args.args[0]
    assert all(flag not in plain for flag in ("--hwpx-auto-layout", "--hwpx-publication",
        "--hwpx-body-pt", "--hwpx-line-percent", "--no-highlight"))
    app.v_layout.set(gui.LAYOUT_LABELS["source"])
    app._sync_run_card()
    assert "원본 모양" in app.b_hwpx_export.cget("text") and not app.v_layout_active.get()
    app.b_layout_check.invoke()
    assert app.layout_key() == "flow" and "--hwpx-auto-layout" in app._build_opts()
    assert app.v_layout_look.get() == "edition"
    app.b_look_source.invoke()
    assert app.layout_key() == "source" and "--hwpx-auto-layout" not in app._build_opts() and not app.v_layout_active.get()
    app.b_look_edition.invoke()
    assert app.layout_key() == "flow" and "--hwpx-publication" in app._build_opts() and app.v_layout_active.get()
    app._hwpx_output_rules = {"hwpx_original_text": True}
    app._sync_run_card()
    assert app.b_layout_check.instate(["disabled"])
    assert "--hwpx-auto-layout" not in app._build_opts()
    app._hwpx_output_rules = {"hwpx_source_typography": False}
    app._sync_run_card()
    assert app.b_layout_ai.instate(["disabled"]) and "--hwpx-auto-layout" not in app._build_opts()
    app._hwpx_output_rules = {}
    app.v_template.set("책별 양식.hwpx")
    assert "--hwpx-auto-layout" not in app._build_opts()


def _publication_dialog(app):
    def open_format():
        app.b_layout_format.invoke()
        dialog = app.grab_current()
        body, line, review = (dialog.fields._fields[key][-1] for key in ("body", "line", "review"))
        return body, line, review, dialog

    body, line, review, dialog = open_format()
    assert (body.get(), line.get(), review.get()) == ("11.5", "165", "숨기기")
    assert tuple(body["values"])[::12] == ("9", "15")
    assert tuple(line["values"])[::60] == ("140", "200")
    body.set("12.5")
    line.set("171")
    review.set("표시하기")
    dialog.save_button.invoke()
    cfg = gui.load_config()
    assert (cfg["hwpx_body_pt"], cfg["hwpx_line_percent"], cfg["hwpx_publication_review_colors"]) == (
        11.5, 165, False)
    book = gui.load_book_settings(app.work())
    assert (book["hwpx_body_pt"], book["hwpx_line_percent"], book["hwpx_publication_review_colors"]) == (
        12.5, 171, True)
    assert cfg["highlight"] and app.v_hl.get()
    body, line, review, dialog = open_format()
    assert (body.get(), line.get(), review.get()) == ("12.5", "171", "표시하기")
    dialog.reset_button.invoke()
    assert (body.get(), line.get(), review.get()) == ("11.5", "165", "숨기기")
    next(w for w in _children(dialog) if isinstance(w, ttk.Button) and w.cget("text") == "취소").invoke()
    assert layout.Publication.read(app) == layout.Publication(12.5, 171, True)


def _ai_run(app, monkeypatch, reuse):
    work = Work(app.pdf(), app.work())
    if reuse:
        for i in (1, 3, 4):
            work.save_record(i, rec(i, [text_region("body", [f"{i}쪽 판독"])]))
        app.b_layout_check.invoke()
    app.v_pages.set("1,3-4")
    app._book_source_review = True
    ask = Mock(side_effect=[False, True])
    errors = Mock()
    monkeypatch.setattr(layout.messagebox, "askyesno", ask)
    monkeypatch.setattr(layout.messagebox, "showerror", errors)
    app.b_layout_ai.invoke()
    dialog = app.grab_current()
    connect = next(w for w in _children(dialog) if isinstance(w, ttk.Combobox))
    connect.current(1 if reuse else 0)
    field = next(w for w in _children(dialog) if type(w) is ttk.Entry)
    if not reuse:
        next(w for w in _children(dialog) if isinstance(w, ttk.Radiobutton) and "로컬 OCR" in w.cget("text")).invoke()
    check = next(w for w in _children(dialog) if isinstance(w, ttk.Button) and "확인" in w.cget("text"))
    assert not field.get()
    check.invoke()
    field.insert("end", "2")
    check.invoke()
    assert errors.call_count == 2 and not ask.called and not app.start.called
    field.delete(0, "end")
    field.insert("end", "3-4")
    instruction = next(w for w in _children(dialog) if isinstance(w, Text) or type(w).__name__ == "WindowsPrompt")
    assert not instruction.get("1.0", "end-1c")
    instruction.insert("end", "가" * 1201)
    check.invoke()
    assert errors.call_count == 3 and not ask.called and not app.start.called
    instruction.delete("1.0", "end")
    custom = "- 제목을 가운데로\n- 약재마다 독립 문단을 만들어줘"
    if reuse:
        instruction.insert("end", custom)
    check.invoke()
    assert ask.call_args.kwargs["default"] == "no"
    assert "3,4" in ask.call_args.args[1] and "이미지" in ask.call_args.args[1]
    disclosure = ask.call_args.args[1]
    from yeone_ocr.publication_design import PROMPT
    assert (custom if reuse else PROMPT) in disclosure
    assert "OCR 영역 번호" in disclosure and "본문·제목·설명문" in disclosure
    assert "원본 이미지" in disclosure and "배치 설계 지시문" in disclosure
    assert "HWPX 문단" not in disclosure and Path(app.pdf()).name in disclosure
    assert any(layout._SCOPE in w.cget("text") for w in _children(dialog) if isinstance(w, ttk.Label))
    assert not app.start.called
    check.invoke()
    args = app.start.call_args.args[0]
    parsed = cli.build_parser().parse_args(args)
    assert parsed.hwpx_auto_layout and parsed.hwpx_layout_pages == "3,4"
    assert parsed.hwpx_publication and (parsed.hwpx_body_pt, parsed.hwpx_line_percent) == (12.5, 171)
    assert args.count("--hwpx-publication") == args.count("--hwpx-body-pt") == 1
    assert not parsed.no_highlight
    if reuse:
        assert parsed.hwpx_design_instruction == custom and custom not in layout.log_command(args)
        assert custom not in layout.log_command(["--hwpx-design-instruction", custom])
        assert custom not in str(gui.load_config())
    else:
        assert not any(a.startswith("--hwpx-design-instruction") for a in args)
    assert cli._check_document(parsed) is None
    assert args.count("--hwpx-auto-layout") == 1
    assert args[args.index("--hwpx-layout-pages") + 1] == "3,4"
    assert args[args.index("--hwpx-layout-ai") + 1] == ("claude" if reuse else "chatgpt")
    assert "--source-review" not in args and args.count("--no-context-model") == 1 and parsed.no_context_model
    if reuse:
        assert args[0] == "build" and "--reuse-records" in args
    else:
        assert args[0] == "run" and args[args.index("--ocr-strategy") + 1] == "local-fast"
        assert "--local-ai-review" not in args and "--no-adjudicate" in args
    assert app.v_hwpx_auto_layout.get() == (not reuse)
    assert "--hwpx-layout-ai" not in app._build_opts() and ("--hwpx-auto-layout" in app._build_opts()) == (not reuse)
    assert not any(k.startswith("hwpx_layout_ai") or k.startswith("hwpx_layout_pages") for k in app.cfg)
