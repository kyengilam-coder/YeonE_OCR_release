"""Native menus must keep the same actions and locks as the main window."""

import tkinter as tk
from tkinter import ttk
from unittest.mock import Mock, patch

import pytest

from yeone_ocr import gui_workspace_menu as workspace


@pytest.fixture(scope="module")
def display():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if "display" in str(exc):
            pytest.skip("Tk requires a display")
        raise
    root.withdraw()
    yield root
    root.destroy()


@pytest.fixture
def app(display, tmp_path):
    root = tk.Toplevel(display)
    root.withdraw()
    root.colors = {"PANEL": "#ffffff", "INK": "#102434", "SEAL_HI": "#005451", "SEAL": "#006b67", "EDGE": "#687b88"}
    root.fonts = {"BODY": "TkDefaultFont", "BODY_B": "TkHeadingFont"}
    root.px = lambda n: n
    root._selected_tab = 0
    root.running = False
    root.v_detail = tk.BooleanVar(root)
    root.v_adv = tk.BooleanVar(root)
    root.v_hwpx = tk.StringVar(root)
    root.ctable = ttk.Treeview(root)
    root.pdf = Mock(return_value="")
    root.pdf2 = Mock(return_value="")
    root.work = Mock(return_value=tmp_path / "작업자료")
    root.result_dir = Mock(return_value=tmp_path)
    root._tab_buttons = [ttk.Radiobutton(root) for _ in range(4)]
    for name in (
        "menu",
        "stop",
        "stop2",
        "estimate",
        "export",
        "hwpx_export",
        "run_pdf",
        "common_format",
        "layout_format",
        "layout_ai",
        "edit_resume",
        "edit_repair",
        "edit_quality",
        "open_hwpx",
        "open_pdf",
        "open_work",
        "open_review",
    ):
        setattr(root, "b_" + name, ttk.Button(root))
    root.ocr_request = Mock()
    root.b_run = ttk.Button(root, text="OCR 시작", command=root.ocr_request)
    for name in [
        "choose_pdf",
        "choose_images",
        "paste_screenshot",
        "open_source",
        "clear_image_input",
        "pick_pdf2",
        "pick_hwpx",
        "pick_styles",
        "do_collate_index",
        "open_collate_editor",
        "open_collate_report",
        "open_collated",
        "make_book_rule",
        "open_book_settings",
        "do_recheck",
        "open_output_folder",
        "tidy_result_folder",
        "open_result_editor",
        "open_local_comparison",
        "open_confusion_ledger",
        "set_simple_view",
        "open_advanced_tools",
        "show_help",
        "check_updates",
        "install_packages",
    ]:
        setattr(root, name, Mock())
    try:
        yield root
    finally:
        root.destroy()


def submenu(root, label):
    return root.nametowidget(root.entrycget(label, "menu"))


def test_new_menu_uses_existing_ocr_flow_and_is_keyboard_ready(app):
    with patch.object(workspace, "open_ai_document_editor") as editor, patch.object(tk.Menu, "tk_popup") as popup:
        assert workspace.post_menu(app) == "break"
        assert popup.call_args.args[-1] == 0
        first = app._menu
        assert first.entrycget("이 책 설정…", "state") == "disabled"
        assert first.entrycget("공통 문서 서식…", "state") == "normal"
        first.invoke("AI 문서 편집…")
        editor.assert_called_once_with(app)
        submenu(first, "OCR·내보내기").invoke("OCR 시작")
        app.ocr_request.assert_not_called()
        app.pdf.return_value = "책.pdf"
        workspace.post_menu(app)
        assert not first.winfo_exists()
        menu = app._menu
        assert submenu(menu, "편집 정교화").entrycget("이 책 문서 서식…", "state") == "normal"
        menu.invoke("이 책 설정…")
        app.make_book_rule.assert_called_once_with()
        submenu(menu, "OCR·내보내기").invoke("OCR 시작")
        app.ocr_request.assert_called_once_with()
        assert submenu(menu, "OCR·내보내기").entrycget("기타 OCR 작업…", "state") == "normal"
        submenu(menu, "보기·설정").invoke("자세히 보기")
        app.set_simple_view.assert_called_once_with(False)


def test_read_only_links_stay_available_during_ocr_and_locks_follow_the_controls(app):
    app.pdf.return_value = "책.pdf"
    app.b_edit_resume.state(["disabled"])
    assert submenu(workspace.make_menu(app), "편집 정교화").entrycget("편집 이어하기", "state") == "disabled"
    app.running = True
    menu = workspace.make_menu(app)
    assert menu.entrycget("현재 작업 중지", "state") == "normal"
    assert menu.entrycget("AI 문서 편집…", "state") == "disabled"
    assert submenu(menu, "결과 열기").entrycget("HWPX 열기", "state") == "normal"
    assert submenu(menu, "도움말·업데이트").entrycget("업데이트 확인", "state") == "disabled"
    submenu(menu, "OCR·내보내기").invoke("OCR 시작")
    app.ocr_request.assert_not_called()


def test_tabs_do_not_reuse_the_previous_pdf_actions(app):
    app.pdf.return_value = "old.pdf"
    app._selected_tab = 1
    menu = workspace.make_menu(app)
    book = submenu(menu, "책갈피 OCR")
    book.invoke("대조할 PDF 고르기…")
    app.pick_pdf2.assert_called_once_with()
    assert book.entrycget("구획 색인", "state") == "disabled"
    assert submenu(menu, "원본 열기").entrycget("현재 원본 보기", "state") == "disabled"
    app.pdf.assert_not_called()
    app._selected_tab = 2
    app.pdf.return_value = "사진.png"
    menu = workspace.make_menu(app)
    menu.invoke("이 책 설정…")
    app.open_book_settings.assert_called_once_with()
    submenu(menu, "원본 열기").invoke("이미지 추가…")
    app.choose_images.assert_called_once_with(append=True)
    app.make_book_rule.assert_not_called()
    app._selected_tab = 3
    submenu(workspace.make_menu(app), "도움말·업데이트").invoke("도움말")
    app.show_help.assert_called_once_with()
