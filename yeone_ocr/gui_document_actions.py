"""Document actions offered after a book has been selected."""
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from .output_names import next_document_path
from .state import INTERNAL_DIR, public_root, work_dir_in


def _show(app, menu, button):
    previous = vars(app).get('_document_menu')
    if previous is not None:
        previous.destroy()
    app._document_menu = menu
    try:
        menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
    finally:
        menu.grab_release()


def start_ocr(app):
    from .gui_run_start import recorded_pages

    if app.running or not app._need_pdf():
        return
    current = app.selected_result_work()
    if Path(app.pdf()).suffix.lower() == ".pdf" and recorded_pages(current):
        decision = messagebox.askyesnocancel(
            "기존 OCR 기록", "저장된 판독에서 혼합 글줄을 정밀 재인식할까요?\n\n"
            "예 — 출력 형식을 선택하고 정밀 재인식한 사본 만들기\n"
            "아니요 — 기본 작업에서 현재 설정대로 OCR 진행", parent=app)
        if decision is None:
            return
        if decision:
            choose_export(app, precise=True)
            return
    app.do_run()


def choose_export(app, pdf_only=False, *, precise=False):
    """Choose a saved reading folder and show the output location before export."""
    if app.running or not app._need_pdf():
        return
    dialog = tk.Toplevel(app)
    dialog.title("정밀 재인식" if precise else ("문자 PDF 만들기" if pdf_only else "HWPX로 출력"))
    dialog.transient(app)
    frame = ttk.Frame(dialog, padding=16)
    frame.pack(fill="both", expand=True)
    frame.columnconfigure(0, weight=1)
    current = app.selected_result_work()
    folder = tk.StringVar(dialog, str(current))
    output = tk.StringVar(dialog)
    as_pdf = tk.BooleanVar(dialog, pdf_only)

    def set_folder(path):
        folder.set(str(path))
        output.set("저장 위치  " + str(public_root(path) / "out"))

    def browse():
        selected = filedialog.askdirectory(parent=dialog, title="OCR 결과 폴더 또는 작업자료 선택",
                                            initialdir=str(Path(app.pdf()).parent))
        if selected:
            path = Path(selected)
            set_folder(path if path.name == INTERNAL_DIR else work_dir_in(path))

    def submit():
        path = Path(folder.get())
        if not (path / "source.json").is_file() or not any((path / "readings").glob("p*.json")):
            messagebox.showerror("OCR 기록 없음", "판독 기록이 있는 폴더를 선택하거나 OCR을 먼저 실행하세요.", parent=dialog)
            return
        pdf = as_pdf.get()
        dialog.destroy()
        export_records(app, pdf_only=pdf, folder=path, precise=precise)

    ttk.Label(frame, text="사용할 OCR 작업 폴더").grid(row=0, column=0, sticky="w")
    ttk.Entry(frame, textvariable=folder, width=54, state="readonly").grid(row=1, column=0, sticky="ew", pady=6)
    ttk.Button(frame, text="찾아보기…", command=browse).grid(row=1, column=1, padx=(6, 0))
    if app.work() != current:
        sources = ttk.Frame(frame)
        sources.grid(row=2, column=0, sticky="w")
        for label, path in (("현재 결과", current), ("기본 작업", app.work())):
            ttk.Button(sources, text=label, command=lambda p=path: set_folder(p)).pack(side="left")
    set_folder(current)
    ttk.Label(frame, textvariable=output, wraplength=520).grid(row=3, column=0, columnspan=2, sticky="w", pady=8)
    if precise:
        formats = ttk.Frame(frame)
        formats.grid(row=4, column=0, sticky="w")
        for label, value in (("원본 배치 HWPX", False), ("문자 PDF", True)):
            ttk.Radiobutton(formats, text=label, variable=as_pdf, value=value).pack(side="left")
    buttons = ttk.Frame(frame)
    buttons.grid(row=5, column=0, columnspan=2, sticky="e", pady=(12, 0))
    ttk.Button(buttons, text="취소", command=dialog.destroy).pack(side="left", padx=6)
    ttk.Button(buttons, text="정밀 재인식 시작" if precise else "만들기", command=submit).pack(side="left")
    dialog.bind("<Escape>", lambda event: dialog.destroy())
    dialog.grab_set()


def export_menu(app, button):
    from .gui import App, REVIEW_ONLY_TEXT
    from .gui_run_start import recorded_pages

    if app.running or not app._need_pdf():
        return
    menu = tk.Menu(app, tearoff=False)
    gemini = tk.Menu(menu, tearoff=False)
    gemini.add_command(label="남은 쪽을 Gemini 앱용 PDF로 내보내기…", command=lambda: _gemini_export(app))
    gemini.add_command(label="복사한 Gemini 판독 가져오기", command=lambda: _gemini_import(app, clipboard=True))
    gemini.add_command(label="Gemini 판독 파일 가져오기…", command=lambda: _gemini_import(app))
    menu.add_cascade(label="Gemini 앱으로 판독", menu=gemini)
    available = App._local_first(app) and recorded_pages(app.work())
    menu.add_command(label=REVIEW_ONLY_TEXT, command=lambda: app.do_run_pdf(review_only=True),
                     state="normal" if available else "disabled")
    menu.add_command(label="OCR 후 문자 PDF 만들기", command=app.do_run_pdf)
    _show(app, menu, button)


def review_menu(app, button):
    menu = tk.Menu(app, tearoff=False)
    menu.add_command(label='AI 문서 편집…', command=lambda: open_ai_document_editor(app))
    if not app.pdf():
        _show(app, menu, button)
        return
    menu.add_separator()
    recheck = (public_root(app.selected_result_work()) / '재판독_비교.json').is_file()
    if recheck:
        menu.add_command(label='재판독 변경 검토·확정', command=app.open_review)
    menu.add_command(label='원본과 HWPX 나란히 대조·편집', command=app.open_result_editor)
    if not recheck:
        menu.add_command(label='쪽별 판독 표시 보기', command=app.open_review)
    menu.add_command(label='모델별 판독 비교·교정', command=app.open_local_comparison)
    _show(app, menu, button)


def open_ai_document_editor(app):
    from .gui_ai_document_edit import AIDocumentEditor
    from .gui_result_versions import ResultNavigation

    if app.running:
        messagebox.showinfo("AI 문서 편집", "현재 OCR이 끝난 뒤 AI 문서 편집을 열어 주세요.", parent=app)
        return
    source = app.pdf()
    work = app.selected_result_work() if source else None
    directory = public_root(work) / 'out' if work is not None else None
    hwpx = ResultNavigation._result_file(app, '.hwpx') if source else None

    def saved(pdf, path):
        if source and Path(pdf).resolve() == Path(source).resolve() and path.parent == directory:
            try:
                app.select_output_file(work, path, label='AI 편집본', source=pdf)
            except (OSError, ValueError):
                app._append(f"AI 편집본 저장 · {path}\n")

    AIDocumentEditor(app, pdf=source, hwpx=hwpx, output_directory=directory, on_saved=saved)


def _gemini_task(app, caption, operation, *args):
    """Keep the window responsive while the selected book is locked by the modal dialog."""
    window = tk.Toplevel(app)
    window.title("Gemini 앱 판독")
    window.transient(app)
    window.protocol("WM_DELETE_WINDOW", lambda: None)
    ttk.Label(window, text=caption).pack(padx=24, pady=(18, 8))
    bar = ttk.Progressbar(window, mode="indeterminate")
    bar.pack(fill="x", padx=24, pady=(0, 18))
    bar.start()
    window.grab_set()
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(operation, *args)

        def check():
            if future.done():
                bar.stop()
                window.destroy()
            else:
                window.after(75, check)

        window.after(75, check)
        app.wait_window(window)
        return future.result()


def _gemini_export(app):
    from .gemini_app_exchange import export_batch
    from .gui import APP_NAME, open_path
    from .gui_run_start import recorded_pages
    from .state import Work, target_pages

    work = Work(app.pdf(), app.work(), initialize=False)
    scope = app.v_pages.get().strip()
    try:
        existing = set(recorded_pages(work.dir))
        remaining = [n for n in target_pages(app.pdf(), scope) if n not in existing]
        if not remaining:
            messagebox.showinfo(APP_NAME, "현재 쪽 범위에 판독 기록이 없는 쪽이 없습니다.", parent=app)
            return
        selection = simpledialog.askstring(
            "Gemini 앱에 보낼 원본 쪽",
            f"현재 범위에 판독 기록이 없는 쪽이 {len(remaining):,}개 있습니다.\n"
            "보낼 원본 쪽 번호를 입력하세요(예: 175-178, 185).\n"
            "한 번에 몇 쪽씩 보내면 답변이 중간에 잘릴 가능성이 줄어듭니다.",
            initialvalue=", ".join(map(str, remaining[:5])), parent=app)
        if selection is None or not selection.strip():
            return
        folder = filedialog.askdirectory(parent=app, title="Gemini 앱에 보낼 파일을 저장할 폴더 선택")
        if not folder:
            return
        path, pages, skipped = _gemini_task(app, "Gemini 앱에 보낼 PDF를 만드는 중입니다…",
                                            export_batch, work, Path(folder), scope, selection)
    except (OSError, ValueError, RuntimeError) as exc:
        messagebox.showerror(APP_NAME, f"Gemini 앱용 파일을 내보내지 못했습니다.\n{exc}", parent=app)
        return
    info = (f"원본 {len(pages):,}쪽을 내보냈습니다.\n"
            "Gemini 앱에 [Gemini-업로드.pdf]를 첨부하고 [Gemini-요청문.txt]의 내용을 붙여 넣으세요.\n"
            "답변의 JSON 전체를 복사한 뒤 [복사한 Gemini 판독 가져오기]를 누르세요.")
    if skipped:
        info += f"\n기존 판독이 있거나 현재 쪽 범위 밖인 {len(skipped):,}쪽은 건너뛰었습니다."
    if messagebox.askyesno(APP_NAME, f"{info}\n\n파일을 저장한 폴더를 열까요?", parent=app):
        try:
            open_path(path)
        except OSError:
            messagebox.showinfo(APP_NAME, f"파일을 저장한 폴더\n{path}", parent=app)


def _gemini_import(app, *, clipboard=False):
    from .gemini_app_exchange import import_batch
    from .gui import APP_NAME
    from .state import Work

    if not app._result_editors_ready(app.pdf()):
        return
    try:
        if clipboard:
            response = app.clipboard_get()
        else:
            path = filedialog.askopenfilename(parent=app, title="Gemini 판독 JSON 또는 텍스트 파일",
                                              filetypes=[("Gemini 판독", "*.json *.txt"), ("모든 파일", "*.*")])
            if not path:
                return
            response = Path(path).read_text(encoding="utf-8-sig")
        work = Work(app.pdf(), app.work(), initialize=False)
        added, skipped, missing = _gemini_task(app, "Gemini 판독을 기본 OCR 작업에 합치는 중입니다…",
                                               import_batch, work, response)
    except (OSError, ValueError, RuntimeError, tk.TclError) as exc:
        messagebox.showerror(APP_NAME, f"Gemini 판독을 가져오지 못했습니다.\n{exc}", parent=app)
        return
    finally:
        app._request_counts(refresh=True)
        app.refresh_table()
    info = f"기본 OCR 작업에 {len(added):,}쪽을 추가했습니다."
    if added:
        info += "\n가져온 판독은 검수 화면에서 원본과 대조할 수 있습니다."
    if skipped:
        info += f"\n이미 기록이 있는 {len(skipped):,}쪽은 건너뛰었습니다."
    if missing:
        info += f"\n이번 답변에 빠진 {len(missing):,}쪽은 결과가 나오면 따로 가져올 수 있습니다."
    messagebox.showinfo(APP_NAME, info, parent=app)


def export_records(app, pdf_only=False, folder=None, *, precise=False, ai_layout=None, resume=False):
    """Format selected readings using the same options as the main HWPX action."""
    from .gui import APP_NAME, App, template_ok, preset_ok
    if app.running or not app._need_pdf() or not App._result_editors_ready(app, app.pdf()):
        return
    if not pdf_only and not App._corrections_ok(app):
        return
    if folder is None:
        selected = filedialog.askdirectory(parent=app, title='기존 OCR 작업자료 또는 결과 폴더 선택',
                                           initialdir=str(Path(app.pdf()).parent))
        if not selected:
            return
        folder = Path(selected)
        if folder.name != INTERNAL_DIR:
            folder = work_dir_in(folder)
    if not (folder / 'source.json').is_file() or not any((folder / 'readings').glob('p*.json')):
        messagebox.showerror(APP_NAME, '선택한 폴더에서 원본 정보와 OCR 기록을 찾을 수 없습니다.', parent=app)
        return
    out_dir = public_root(folder) / 'out'
    precision_option = ['--mixed-line-recheck'] if precise else []
    if pdf_only:
        out = next_document_path(out_dir, app.pdf(), '.pdf')
        app.start(['textlayer', app.pdf(), '--work', str(folder), '--out', str(out)] + app._pages() + precision_option,
                  '정밀 재인식 문자 PDF 만들기' if precise else '기존 OCR로 문자 PDF 만들기', open_after=out)
        return
    app._env_need_key = False
    if app._prepare_env() and (precise or (template_ok(app) and preset_ok(app))):
        options = ['--layout', 'source'] + precision_option if precise else [opt for opt in app._build_opts() if opt != '--textlayer-pdf']
        if resume:
            options = [item for item in options if item != "--source-review"]
            options.append("--hwpx-resume")
        if ai_layout is not None and not precise:
            from .gui_hwpx_layout import with_ai
            options = with_ai(options, ai_layout)
        if '--no-context-model' not in options:
            options.append('--no-context-model')
        app.start(['build', app.pdf(), '--work', str(folder), '--reuse-records']
                  + app._pages() + options, ('편집 이어하기' if resume else 'AI 자동 보완' if getattr(ai_layout,'repair',False) else
                                              '정밀 재인식 HWPX 만들기' if precise else '기존 OCR로 HWPX 만들기'),
                  open_after=out_dir)
