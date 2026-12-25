"""Task menu shared by the OCR, comparison and settings screens."""

import tkinter as tk
from pathlib import Path

from . import __version__
from .gui_document_actions import open_ai_document_editor
from .gui_workspace import quick_start
from .runtime import is_frozen
from .state import has_flat_work


def _item(menu, label, command, enabled=True):
    menu.add_command(label=label, command=command, state="normal" if enabled else "disabled")


def _button(menu, label, button, enabled=True):
    # Invoke the screen control to retain the normal dialogs, confirmation and locks.
    _item(menu, label, button.invoke, enabled and not button.instate(["disabled"]))


def make_menu(app):
    """Take a fresh snapshot of the current tab and available actions on each open."""
    colors = app.colors
    theme = {
        "tearoff": False,
        "bg": colors["PANEL"],
        "fg": colors["INK"],
        "activebackground": colors["SEAL_HI"],
        "activeforeground": colors["PANEL"],
        "disabledforeground": colors["EDGE"],
        "selectcolor": colors["SEAL"],
        "bd": 0,
        "relief": "flat",
        "font": app.fonts["BODY"],
    }
    menu = tk.Menu(app, **theme)

    def group(label):
        sub = tk.Menu(menu, **theme)
        menu.add_cascade(label=label, menu=sub, font=app.fonts["BODY_B"])
        return sub

    state = vars(app)
    tab = state.get("_selected_tab", 0)
    ocr = tab in (0, 2)
    source = app.pdf() if ocr else ""
    pdf = tab == 0 and Path(source).suffix.lower() == ".pdf"
    updating = state.get("_update_installing") or (app.running and state.get("_running_cmd") == "update")
    ready = not (app.running or state.get("_planning") or updating)
    can_run = bool(ready and source)

    _item(menu, "빠른 시작 접기" if state.get("_quick_start") else "빠른 시작", lambda: quick_start(app), ready)
    files = group("원본 열기")
    if tab == 2 and source:
        _item(files, "이미지 추가…", lambda: app.choose_images(append=True), ready)
        _item(files, "새 이미지로 교체…", app.choose_images, ready)
    else:
        _item(files, "PDF 고르기…", app.choose_pdf, ready)
        _item(files, "이어서 읽을 책 더하기…", lambda: app.add_to_queue(), pdf)
        _item(files, "이미지 고르기…", app.choose_images, ready)
    _item(files, "이미지 붙여넣기", app.paste_screenshot, ready)
    files.add_separator()
    _item(files, "현재 원본 보기", app.open_source, bool(source))
    if tab == 2:
        preview = state.get("image_preview")
        if preview is not None and preview._page_count > 1:
            _button(files, "이미지 순서 편집…", preview.edit_button, can_run)
        _item(files, "이미지 입력 비우기", app.clear_image_input, can_run)

    if tab == 1:
        # Bookmark work has its own pair of sources. Never act on the last OCR book.
        book = group("책갈피 OCR")
        hwpx = bool(app.v_hwpx.get().strip())
        picked = bool(app.ctable.selection())
        _item(book, "대조할 PDF 고르기…", app.pick_pdf2, ready)
        _item(book, "교정할 HWPX 고르기…", app.pick_hwpx, ready)
        _item(book, "책갈피 스타일 고르기…", app.pick_styles, ready and hwpx)
        if "b_cindex" in state:
            _button(book, "구획 색인", app.b_cindex, ready)
        else:
            _item(book, "구획 색인", app.do_collate_index, ready and hwpx and bool(app.pdf2()))
        book.add_separator()
        _item(book, "선택 구획 대조·편집…", app.open_collate_editor, ready and picked)
        if "b_capply" in state:
            _button(book, "HWPX 전체 교정", app.b_capply, ready)
        _item(book, "선택 구획 결과 보기", app.open_collate_report, picked)
        _item(book, "전체 교정본 열기", app.open_collated, hwpx)
    elif ocr:
        _item(
            menu,
            "이 책 설정…",
            app.make_book_rule if tab == 0 else app.open_book_settings,
            can_run and (tab == 2 or pdf),
        )
        if tab == 0:
            _button(menu, "공통 문서 서식…", app.b_common_format, ready)
            _item(menu, "AI 문서 편집…", lambda: open_ai_document_editor(app), ready)
        menu.add_separator()

        run = group("OCR·내보내기")
        _button(run, app.b_run.cget("text"), app.b_run, can_run)
        _button(run, "비용 미리 보기", app.b_estimate, can_run)
        if tab == 0:
            _item(run, "기존 OCR 재검수·재판독…", app.do_recheck, ready and pdf)
        run.add_separator()
        _button(run, "HWPX로 출력…", app.b_hwpx_export, can_run)
        _button(run, "문자 PDF 만들기…", app.b_run_pdf, can_run)
        _button(run, "기타 OCR 작업…", app.b_export, can_run)

        if tab == 0:
            edit = group("편집 정교화")
            if pdf:
                _button(edit, "이 책 문서 서식…", app.b_layout_format, ready)
            _button(edit, "AI 편집 설계…", app.b_layout_ai, can_run)
            edit.add_separator()
            _button(edit, "편집 이어하기", app.b_edit_resume, can_run)
            _button(edit, "AI 자동 보완…", app.b_edit_repair, can_run)
            _button(edit, "편집 결과 보기", app.b_edit_quality, can_run)

        results = group("결과 열기")
        _button(results, "HWPX 열기", app.b_open_hwpx, source)
        _button(results, "문자 PDF 열기", app.b_open_pdf, source)
        _button(results, "결과 폴더 열기", app.b_open_work, source)
        _item(results, "저장 폴더 열기", app.open_output_folder, bool(source))
        results.add_separator()
        flat = can_run and app.work() == app.result_dir() and has_flat_work(app.result_dir())
        _item(results, "결과 폴더 정리…", app.tidy_result_folder, flat)

    if app.running and not updating:
        _button(menu, "현재 작업 중지", app.b_stop2 if tab == 1 else app.b_stop)
    review = group("검수·교정")
    if ocr:
        _item(review, "원본과 HWPX 나란히 대조·편집…", app.open_result_editor, can_run)
        _button(review, "검수 화면 열기", app.b_open_review, source)
        review.add_separator()
        from .gui_quick_review import open_glyph_forms, open_quick_review
        _item(review, "빠른 교정 — 의심 글자만 차례로…", lambda: open_quick_review(app), can_run)
        _item(review, "이 책의 자형 고르기…", lambda: open_glyph_forms(app), can_run)
        review.add_separator()
    _item(review, "OCR 모델 비교·교정…", app.open_local_comparison, ready)
    _item(review, "엔진 혼동 장부…", app.open_confusion_ledger, not updating)

    menu.add_separator()
    view = group("보기·설정")
    view.add_checkbutton(
        label="자세히 보기", variable=app.v_detail, command=lambda: app.set_simple_view(not app.v_detail.get())
    )
    expanded = app.v_adv.get() and app.v_detail.get()
    if ocr:
        _item(view, "고급 도구 접기" if expanded else "고급 도구 펼치기", app.open_advanced_tools, ready)
    if tab != 3 and "b_log_toggle" in state:
        _item(view, "진행 기록 " + ("접기" if app.nb.winfo_manager() else "펼치기"), app.b_log_toggle.invoke)
    view.add_separator()
    for index, name in ((0, "일반 OCR"), (2, "이미지 OCR"), (1, "책갈피 OCR"), (3, "설정")):
        _button(view, name, app._tab_buttons[index], index != tab and not updating)

    help_menu = group("도움말·업데이트")
    _item(help_menu, "도움말", app.show_help)
    _item(help_menu, "업데이트 확인", app.check_updates, ready)
    _item(help_menu, "구성요소 점검" if is_frozen() else "패키지 설치·점검", app.install_packages, ready)
    menu.add_separator()
    menu.add_command(label=f"연어OCR  v{__version__}", state="disabled")
    return menu


def post_menu(app):
    """Post under the header button with keyboard navigation at the first cascade."""
    previous = vars(app).get("_menu")
    if previous is not None and previous.winfo_exists():
        previous.destroy()
    menu = app._menu = make_menu(app)
    button = app.b_menu
    menu.update_idletasks()
    x = button.winfo_rootx() + button.winfo_width() - menu.winfo_reqwidth()
    y = button.winfo_rooty() + button.winfo_height() + app.px(4)
    try:
        menu.tk_popup(x, y, 0)
    finally:
        menu.grab_release()
    return "break"
