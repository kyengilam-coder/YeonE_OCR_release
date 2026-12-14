"""The AI document editor's PDF reference, chat, and before/after preview."""
from __future__ import annotations

import sys
import re
import time
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread
from weakref import WeakSet
import tkinter as tk
from tkinter import filedialog, font as tkfont, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from .ai_document_edit import QUICK_ALIGN, prepare_preview
from .reflow_range import numbers_for
from .ai_document_pages import read_hwpx_pages
from .gui_preview import preview_image, preview_page_count
from .output_names import next_document_path


PROVIDERS = {"ChatGPT (Codex CLI)": "chatgpt", "Claude (Claude Code)": "claude"}


def _layout_options(app, pdf):
    """Read controls on Tk's thread. A different PDF has its own book settings."""
    from .hwpx_output_rules import conversion_enabled
    from .normalization import load_punctuation_rules
    from .state import load_book_settings, work_dir_in
    source = getattr(app, "pdf", lambda: None)()
    path = Path(pdf)
    if source and Path(source).resolve() == path.resolve():
        settings = {**vars(app).get("_hwpx_output_rules", {}),
                    **vars(app).get("_book_conversion_rules", {})}
    else:
        settings = load_book_settings(work_dir_in(path.with_name(path.stem + "_YeonE_OCR")))
    original = settings.get("hwpx_original_text", False)
    enabled = not original and conversion_enabled(app, "v_punctuation", settings)
    variable = vars(app).get("v_punctuation_rules")
    rules_path = variable.get().strip() if variable is not None else ""
    return dict(original_text=original, punctuation=enabled,
                source_typography=settings.get("hwpx_source_typography", True),
                punctuation_rules=load_punctuation_rules(rules_path) if enabled and rules_path else None)


class AIDocumentEditor(tk.Toplevel):
    def __init__(self, app, *, pdf="", hwpx="", output_directory=None, on_saved=None):
        super().__init__(app)
        self.title("AI 문서 편집")
        from .gui import work_area
        px = getattr(app, "px", round)
        width, height = work_area(self)
        width, height = min(px(1120), width - 24), min(px(790), height - 52)
        self.geometry(f"{width}x{height}")
        self.minsize(min(width, px(790)), min(height, px(590)))
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.output_directory = output_directory
        self.on_saved = on_saved
        self.work = TemporaryDirectory(prefix="yeone-document-edit-", ignore_cleanup_errors=True)
        self.events = Queue()
        self.stop = Event()
        self.history = []
        self.preview = None
        self.last_failed = False
        self.busy = False
        self.request_number = 0
        self.pdf = tk.StringVar(self, value=str(pdf or ""))
        self.hwpx = tk.StringVar(self, value=str(hwpx or ""))
        self.page = tk.StringVar(self, value="1")
        self.hwpx_page = tk.StringVar(self, value="1")
        self.pdf_total = tk.StringVar(self, value="/ — 쪽")
        self.hwpx_total = tk.StringVar(self, value="/ — 쪽")
        self.hwpx_page_note = tk.StringVar(self, value="")
        self.hwpx_index = None
        self.hwpx_index_path = None
        self.hwpx_index_generation = 0
        self.follow_paragraph = None
        self.pdf_page_count = 0
        self.pdf_page_number = 1
        self.hwpx_page_number = 1
        self.page_range = tk.StringVar(self, value="")
        self.paragraph_range = tk.StringVar(self, value="")
        self.design_pages = tk.StringVar(self, value="")
        self.provider = tk.StringVar(self, value=next(iter(PROVIDERS)))
        self.continue_draft = tk.BooleanVar(self, value=True)
        self.status = tk.StringVar(self, value="원본 PDF와 HWPX를 열고 범위를 선택한 뒤 AI 초안을 만들 수 있습니다.")
        self._build()
        self._show_page()
        self._load_hwpx_pages()
        self._unsaved = False
        vars(app).setdefault("_ai_edit_windows", WeakSet()).add(self)
        self.after(100, self._poll)

    def _build(self):
        px = getattr(self.master, "px", round)
        outer = ttk.Frame(self, padding=px(10))
        outer.pack(fill="both", expand=True)
        files = ttk.Frame(outer, style="Card.TFrame", padding=(px(10), 6))
        files.pack(fill="x")
        files.columnconfigure(1, weight=1)
        for i, (label, variable, pattern) in enumerate((
                ("원본 PDF", self.pdf, "*.pdf"), ("편집할 HWPX", self.hwpx, "*.hwpx"))):
            ttk.Label(files, text=label, style="SetVal.TLabel").grid(row=i, column=0, sticky="w", pady=3)
            ttk.Entry(files, textvariable=variable, state="readonly").grid(
                row=i, column=1, sticky="ew", padx=8, pady=2)
            ttk.Button(files, text="파일 열기…", style="Small.TButton",
                       command=lambda v=variable, p=pattern: self._choose(v, p)).grid(
                row=i, column=2, sticky="e")
        scope = ttk.Frame(outer)
        scope.pack(fill="x", pady=5)
        options = ttk.Frame(scope)
        options.grid(row=0, column=0, sticky="w")
        details = ttk.Frame(scope)
        details.grid(row=0, column=1, sticky="w", padx=6)

        # Keep the custom page and paragraph fields together on narrow screens.
        def fit_scope(event):
            narrow = event.width < px(910)
            if narrow != bool(int(details.grid_info()["row"])):
                details.grid_configure(row=int(narrow), column=int(not narrow))

        scope.bind("<Configure>", fit_scope)
        self.scope_mode = tk.StringVar(self, value="page")
        ttk.Label(options, text="편집 범위", style="Status.TLabel").pack(side="left", padx=(6, 8))
        self.scope_buttons = []
        for label, mode in (("현재 쪽", "page"), ("PDF 범위", "pdf"), ("직접 지정", "custom"), ("문서 전체", "all")):
            button = ttk.Radiobutton(options, text=label, variable=self.scope_mode, value=mode,
                                     style="Rail.TRadiobutton", padding=(px(8), 4), command=self._scope_changed)
            button.pack(side="left", padx=(0, 3))
            self.scope_buttons.append(button)
        self.ranges = ttk.Frame(details)
        for label, variable in (("PDF 쪽", self.page_range), ("HWPX 문단", self.paragraph_range)):
            ttk.Label(self.ranges, text=label).pack(side="left", padx=4)
            ttk.Entry(self.ranges, width=11, textvariable=variable).pack(side="left")
        ttk.Label(self.ranges, text="  예 17-20,23").pack(side="left")
        self.pdf_ranges = ttk.Frame(details)
        self.pdf_spec = ttk.Entry(self.pdf_ranges, width=15, textvariable=self.page_range)
        self.pdf_spec.pack(side="left")
        ttk.Label(self.pdf_ranges, text="  예 186-188,190 · HWPX 문단 자동 대조").pack(side="left")
        self.sample_options = ttk.Frame(details)
        ttk.Label(self.sample_options, text="AI 설계 대표 쪽").pack(side="left", padx=(4, 6))
        self.sample_field = ttk.Entry(self.sample_options, textvariable=self.design_pages, width=16)
        self.sample_field.pack(side="left")
        ttk.Label(self.sample_options, text="  비우면 자동 · 최대 6쪽").pack(side="left")
        self.hint = ttk.Label(details, text="원본 맞춤은 PDF와 같은 HWPX 본문을 자동으로 찾습니다.", style="PageHint.TLabel")
        self.hint.pack(side="left")

        panes = ttk.Panedwindow(outer, orient="horizontal")
        reference = ttk.Frame(panes, width=px(320))
        work_area = ttk.Frame(panes)
        ttk.Style(self).configure("Editor.TNotebook.Tab", padding=(px(4), px(5)))
        self.tabs = ttk.Notebook(work_area, style="Editor.TNotebook")
        panes.add(reference, weight=1)
        panes.add(work_area, weight=2)

        self.pdf_nav = self._page_bar(reference, "PDF 쪽", self.page, self.pdf_total,
                                      self._show_page, "이 쪽 참조", self._use_pdf_page)
        canvas = ttk.Frame(reference, style="Panel.TFrame")
        canvas.pack(fill="both", expand=True)
        self.pdf_view = ttk.Label(canvas, anchor="center", style="Panel.TLabel")
        self.pdf_view.place(relwidth=1, relheight=1)
        self._thumbnail = None
        self.pdf_view.bind("<Configure>", self._fit_pdf)

        self.hwpx_nav = self._page_bar(work_area, "HWPX 쪽", self.hwpx_page, self.hwpx_total,
                                       self._show_hwpx_page, "이 쪽 편집", self._use_hwpx_page)
        ttk.Label(work_area, textvariable=self.hwpx_page_note, style="PageHint.TLabel").pack(anchor="w", pady=(0, 3))
        self.tabs.pack(fill="both", expand=True)
        self.hwpx_view = self._tab("HWPX 쪽 보기")
        self.plan_view = self._tab("AI 설계안")
        self.plan_view.tag_configure("plan-heading", foreground="#007865", spacing1=12, spacing3=4)
        self.plan_view.tag_configure("plan-check", foreground="#90530d", spacing1=4, spacing3=7)
        self._append(self.plan_view, "원본 PDF와 HWPX를 열고 범위를 선택하세요.\n"
                     "아래 ‘AI 초안 먼저 만들기’를 누르면 설계안과 편집 미리보기를 함께 만듭니다.")
        self.chat = self._tab("채팅")
        self.paragraphs = self._tab("문단 목록")
        self.before = self._tab("편집 전")
        self.after_edit = self._tab("미리보기")
        self.after_edit.configure(wrap="char")
        self.preview_marks = {}
        self.paragraph_generation = 0
        self.style_fonts = {}
        self.tabs.bind("<<NotebookTabChanged>>", self._refresh_paragraph_list)

        # Reserve the composer and save controls first, even when the PDF
        # thumbnail requests more vertical space at high Windows DPI.
        footer = ttk.Frame(outer, style="Card.TFrame", padding=(px(10), 7))
        footer.pack(side="bottom", fill="x", pady=(7, 0))
        design = ttk.Frame(footer, style="Panel.TFrame")
        design.pack(fill="x")
        self.design_button = ttk.Button(design, text="AI 초안 먼저 만들기",
                                        style="SealOut.TButton", command=lambda: self._send("AI 편집 설계"))
        self.design_button.pack(side="left")
        ttk.Label(design, text="지시문 없이도 원본을 분석해 읽는 순서와 문단·글자 모양을 제안합니다.",
                  style="Hint.TLabel", wraplength=px(520)).pack(side="left", padx=8)
        controls = ttk.Frame(footer, style="Panel.TFrame")
        controls.pack(fill="x", pady=(4, 3))
        ttk.Label(controls, text="AI 연결", style="SetVal.TLabel").pack(side="left")
        ttk.Combobox(controls, values=list(PROVIDERS), textvariable=self.provider,
                     state="readonly", width=19).pack(side="left", padx=6)
        ttk.Checkbutton(controls, text="직전 미리보기에서 이어서 편집",
                        variable=self.continue_draft, command=self._load_hwpx_pages).pack(side="left")
        quick = ttk.Menubutton(controls, text="바로 정렬 ▾")
        menu = tk.Menu(quick, tearoff=False)
        for label in QUICK_ALIGN:
            menu.add_command(label=label, command=lambda label=label: self._send(label))
        quick.configure(menu=menu)
        quick.pack(side="right")
        self.quick = quick
        self.match_button = ttk.Button(controls, text="PDF 원본 맞춤", style="Small.TButton",
                                       command=lambda: self._send("PDF 원본 맞춤"))
        self.match_button.pack(side="right", padx=4)
        ttk.Label(footer, text="PDF 원본 맞춤은 PC에서 실행합니다. 지시문으로 AI에 요청하면 쪽 이미지·문단·대화를 전송합니다.",
                  style="Hint.TLabel", wraplength=px(730)).pack(anchor="w")
        if sys.platform == "win32":
            from .windows_prompt import WindowsPrompt
            self.instruction = WindowsPrompt(footer, self._send)
        else:
            self.instruction = ScrolledText(footer, height=4, wrap="word", undo=True, font="TkTextFont",
                                            padx=8, pady=4, relief="flat", highlightthickness=1,
                                            highlightbackground="#D8E2EB", highlightcolor="#007865")
            self.instruction.bind("<Control-Return>", lambda event: self._send() or "break")
        self.instruction.pack(fill="x", pady=4)
        buttons = ttk.Frame(footer, style="Panel.TFrame")
        buttons.pack(fill="x")
        self.send_button = ttk.Button(buttons, text="미리보기  Ctrl+Enter", style="Seal.TButton", command=self._send)
        self.send_button.pack(side="left")
        self.stop_button = ttk.Button(buttons, text="중지", state="disabled", command=self._stop)
        self.stop_button.pack(side="left", padx=6)
        self.open_button = ttk.Button(buttons, text="미리보기 HWPX 열기", state="disabled", command=self._open)
        self.open_button.pack(side="right")
        self.save_button = ttk.Button(buttons, text="새 HWPX로 저장…", state="disabled",
                                      style="Ink.TButton", command=self._save)
        self.save_button.pack(side="right", padx=6)
        ttk.Label(footer, textvariable=self.status, background="#E3F7F2", foreground="#0D1930",
                  padding=(8, 4), wraplength=px(720)).pack(fill="x", pady=(5, 0))
        panes.pack(fill="both", expand=True)

    @staticmethod
    def _page_bar(parent, label, variable, total, jump, use_label, use_page):
        nav = ttk.Frame(parent)
        nav.pack(fill="x", pady=(0, 4))
        ttk.Label(nav, text=label, style="Status.TLabel").pack(side="left", padx=(0, 4))
        compact = dict(style="Small.TButton", padding=(3, 1))
        previous = ttk.Button(nav, text="‹", width=2, command=lambda: jump(-1), **compact)
        previous.pack(side="left")
        field = ttk.Entry(nav, width=5, textvariable=variable, justify="center")
        field.pack(side="left", padx=3)
        field.bind("<Return>", lambda event: jump() or "break")
        ttk.Label(nav, textvariable=total, style="PageHint.TLabel").pack(side="left", padx=(0, 3))
        go = ttk.Button(nav, text="이동", width=4, command=jump, **compact)
        go.pack(side="left")
        following = ttk.Button(nav, text="›", width=2, command=lambda: jump(1), **compact)
        following.pack(side="left", padx=(3, 0))
        use = ttk.Button(nav, text=use_label, command=use_page, **compact)
        use.pack(side="left", padx=(5, 0))
        AIDocumentEditor._page_buttons((previous, field, go, following, use), 1, 0)
        return previous, field, go, following, use

    @staticmethod
    def _page_buttons(buttons, number, count):
        for button, enabled in zip(buttons, (number > 1 and count > 0, count, count,
                                             number < count, count)):
            button.configure(state="normal" if enabled else "disabled")

    def _page_number(self, input_value, current, count, offset):
        if offset:
            return min(count, max(1, current + offset))
        try:
            number = int(input_value.get().strip())
        except ValueError:
            number = 0
        if not 1 <= number <= count:
            input_value.set(str(current))
            self.status.set(f"1~{count} 사이의 쪽 번호를 입력하세요.")
            return None
        return number

    def _tab(self, title):
        text = ScrolledText(self.tabs, wrap="word", state="disabled", padx=12, pady=8,
                            width=32, height=4, font="TkTextFont", foreground="#0D1930",
                            background="#FFFFFF", selectbackground="#007865", selectforeground="#FFFFFF",
                            relief="flat", borderwidth=0)
        for align in ("left", "center", "right"):
            text.tag_configure(align, justify=align)
        text.tag_configure("position", foreground="#007865", spacing1=9, spacing3=3)
        self.tabs.add(text, text=title)
        return text

    @staticmethod
    def _append(widget, message, tag="left"):
        widget.configure(state="normal")
        widget.insert("end", message, tag)
        widget.configure(state="disabled")

    @staticmethod
    def _clear(widget):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.configure(state="disabled")

    def _choose(self, variable, pattern):
        if self.busy:
            return
        path = filedialog.askopenfilename(parent=self, filetypes=[(pattern[2:].upper(), pattern)])
        if not path or path == variable.get() or not self._may_discard():
            return
        self._unsaved = False
        variable.set(path)
        self.scope_mode.set("page")
        self.design_pages.set("")
        self.tabs.select(self.hwpx_view)
        self._scope_changed()
        self.preview = None
        self.preview_marks.clear()
        self.history.clear()
        for widget in (self.chat, self.plan_view, self.paragraphs, self.before, self.after_edit, self.hwpx_view):
            self._clear(widget)
        self._buttons()
        if variable is self.pdf:
            self.page.set("1")
            self.pdf_page_number = 1
            self.pdf_page_count = 0
            self.page_range.set("")
            self._show_page()
        else:
            self.paragraph_range.set("")
        self._load_hwpx_pages(select_tab=variable is self.hwpx, reset=variable is self.hwpx)
        self.status.set("파일을 열었습니다. 범위를 선택하고 AI 초안을 만들거나 편집 지시를 입력하세요.")
        self._refresh_paragraph_list()

    def _fit_pdf(self, event=None):
        """Fit the cached thumbnail without reopening or rendering the PDF on resize."""
        image = self._thumbnail
        view = self.pdf_view
        width, height = view.winfo_width() - 6, view.winfo_height() - 6
        if image is None or min(width, height) < 1:
            return
        scale = min(width / image.width, height / image.height, 1)
        size = max(1, round(image.width * scale)), max(1, round(image.height * scale))
        previous = getattr(view, "image", None)
        if event is not None and previous and (previous.width(), previous.height()) == size:
            return
        from PIL import ImageTk
        view.image = ImageTk.PhotoImage(image if size == image.size else image.resize(size), master=self)
        view.configure(image=view.image, text="")

    def _show_page(self, offset=0):
        if not self.pdf.get():
            return
        try:
            if not self.pdf_page_count:
                self.pdf_page_count = preview_page_count(self.pdf.get())
            count = self.pdf_page_count
            self.pdf_total.set(f"/ {count}쪽")
            n = self._page_number(self.page, self.pdf_page_number, count, offset)
            if n is None:
                return
            self._thumbnail = preview_image(self.pdf.get(), (345, 510), n - 1)
            self._fit_pdf()
            self.pdf_page_number = n
            self.page.set(str(n))
            self._page_buttons(self.pdf_nav, n, count)
            if n in self.preview_marks:
                for widget, position in self.preview_marks[n].items():
                    widget.yview(position)
        except (ValueError, RuntimeError, OSError) as exc:
            self._thumbnail = self.pdf_view.image = None
            self.pdf_view.configure(image="", text=str(exc))

    def _visible_range(self):
        if not self.hwpx_index or not self.hwpx_index.pages:
            return ""
        rows = self.hwpx_index.pages[self.hwpx_page_number - 1]
        return f"{rows[0].paragraph}-{rows[-1].paragraph}" if rows else ""

    def _scope_changed(self):
        mode = self.scope_mode.get()
        self.sample_options.pack_forget()
        self.hint.pack_forget()
        self.ranges.pack_forget()
        self.pdf_ranges.pack_forget()
        if mode in ("custom", "pdf"):
            self.page_range.set(str(self.pdf_page_number))
            if mode == "pdf":
                self.pdf_ranges.pack(side="left")
                self.pdf_spec.focus_set()
                self.pdf_spec.selection_range(0, "end")
            else:
                self.ranges.pack(side="left")
                self.paragraph_range.set(self._visible_range())
        elif mode == "all":
            self.sample_options.pack(side="left")
        else:
            self.hint.pack(side="left")
        self._refresh_paragraph_list()

    def _scope(self):
        mode = self.scope_mode.get()
        if mode == "all":
            return "", ""
        if mode == "pdf":
            spec = self.page_range.get().strip()
            if not spec:
                raise ValueError("편집할 PDF 쪽 범위를 입력하세요.")
            numbers_for(spec, self.pdf_page_count)
            return spec, ""
        if mode == "page":
            if not self.pdf_page_count or not self._visible_range():
                raise ValueError("두 파일의 쪽을 불러온 뒤 본문이 있는 쪽을 선택하세요.")
            return str(self.pdf_page_number), self._visible_range()
        pages, paras = (v.get().strip().replace("–", "-") for v in (self.page_range, self.paragraph_range))
        if not pages or not paras:
            raise ValueError("PDF 쪽과 HWPX 문단 번호를 모두 입력하세요.")
        return pages, paras

    def _custom(self):
        if self.scope_mode.get() != "custom":
            self.scope_mode.set("custom")
            self._scope_changed()

    def _use_pdf_page(self):
        if self.busy:
            return
        if self.scope_mode.get() != "pdf":
            self._custom()
        self.page_range.set(str(self.pdf_page_number))
        self.status.set(f"PDF {self.pdf_page_number}쪽을 참조 범위로 지정했습니다.")

    def _input_hwpx(self):
        return self.preview.path if self.continue_draft.get() and self.preview else self.hwpx.get()

    def _load_hwpx_pages(self, *, select_tab=False, reset=False):
        path = self._input_hwpx()
        if not path:
            return
        if path == self.hwpx_index_path and self.hwpx_index:
            if select_tab:
                self.tabs.select(self.hwpx_view)
            self._show_hwpx_page(select_tab=False)
            return
        self.hwpx_index_generation += 1
        generation = self.hwpx_index_generation
        self.hwpx_index = None
        self.hwpx_index_path = None
        self._page_buttons(self.hwpx_nav, 1, 0)
        self.hwpx_total.set("/ — 쪽")
        self.hwpx_page_note.set("HWPX 쪽 배치를 읽는 중…")
        self._clear(self.hwpx_view)
        if reset:
            self.hwpx_page_number = 1
            self.hwpx_page.set("1")
        if select_tab:
            self.tabs.select(self.hwpx_view)

        def load():
            try:
                result = read_hwpx_pages(path)
            except Exception as exc:
                result = str(exc)
            self.events.put(("hwpx-pages", (generation, path, result)))

        Thread(target=load, name="ai-document-pages", daemon=True).start()

    def _show_hwpx_page(self, offset=0, *, select_tab=True):
        if not self.hwpx_index or not self.hwpx_index.pages:
            return
        count = len(self.hwpx_index.pages)
        n = self._page_number(self.hwpx_page, self.hwpx_page_number, count, offset)
        if n is None:
            return
        self.hwpx_page_number = n
        self.hwpx_page.set(str(n))
        self.hwpx_total.set(f"/ {count}쪽")
        self._page_buttons(self.hwpx_nav, n, count)
        page = self.hwpx_index.pages[n - 1]
        if not page:
            self.hwpx_nav[-1].configure(state="disabled")
        suffix = f" · 문단 {page[0].paragraph}–{page[-1].paragraph}" if page else " · 본문 없음"
        self.hwpx_page_note.set(self.hwpx_index.mode + suffix)
        self._clear(self.hwpx_view)
        for p in page:
            align = p.alignment.lower()
            self._append(self.hwpx_view, p.text + "\n\n", align if align in ("center", "right") else "left")
        self.hwpx_view.see("1.0")
        if select_tab:
            self.tabs.select(self.hwpx_view)

    def _use_hwpx_page(self):
        if self.busy or not self.hwpx_index:
            return
        rows = self.hwpx_index.pages[self.hwpx_page_number - 1]
        if rows:
            self._custom()
            first, last = rows[0].paragraph, rows[-1].paragraph
            self.paragraph_range.set(str(first) if first == last else f"{first}-{last}")
            self.status.set(f"HWPX {self.hwpx_page_number}쪽의 문단을 편집 범위로 지정했습니다.")

    def _refresh_paragraph_list(self, event=None):
        self.paragraph_generation += 1
        generation = self.paragraph_generation
        if self.busy or self.tabs.select() != str(self.paragraphs) or not self.hwpx.get():
            return
        self._clear(self.paragraphs)
        if not self.hwpx_index:
            self._append(self.paragraphs, "HWPX를 읽고 있습니다.")
            return
        try:
            scope = self.hwpx_index.document.scope(self._scope()[1])
        except ValueError as exc:
            self._append(self.paragraphs, str(exc))
            return
        caption = "전체 목록 · PDF 범위는 편집할 때 대조합니다" if self.scope_mode.get()=="pdf" else "현재 편집 대상"
        self._append(self.paragraphs, f"{caption} · 문단 {len(scope):,}개\n", "position")

        def show(start):
            if self.paragraph_generation != generation or self.busy:
                return
            chunk = scope[start:start+80]
            self._append(self.paragraphs, "".join(
                f"{p.id}{'' if p.editable else ' (구조 보호)'}  {p.text}\n" for p in chunk))
            if start+80 < len(scope):
                self.after(8, show, start+80)
        show(0)

    def _buttons(self):
        for control in [self.quick, self.match_button, self.design_button, self.sample_field, self.pdf_spec, *self.scope_buttons, *self.ranges.winfo_children()]:
            control.configure(state="disabled" if self.busy else "normal")
        self.send_button.configure(state="disabled" if self.busy else "normal")
        self.stop_button.configure(state="normal" if self.busy and not self.stop.is_set() else "disabled")
        state = "normal" if self.preview and not self.busy else "disabled"
        self.save_button.configure(state=state, text="이전 결과 저장…" if self.preview and self.last_failed else "새 HWPX로 저장…")
        self.open_button.configure(state=state, text="이전 결과 열기" if self.preview and self.last_failed else "미리보기 HWPX 열기")

    def _send(self, quick=None):
        if self.busy:
            return
        text = quick or self.instruction.get("1.0", "end-1c").strip()
        if not text or quick == "AI 편집 설계":
            quick = "AI 편집 설계"
            text = "원본 PDF와 최대한 비슷하고 한글에서 편집하기 편한 문단과 서식을 먼저 설계해 주세요."
        if not self.pdf.get() or not self.hwpx.get():
            self.status.set("먼저 원본 PDF와 편집할 HWPX를 열어 주세요.")
            return
        pdf, hwpx = self.pdf.get(), self._input_hwpx()
        layout = "design" if quick == "AI 편집 설계" else "local" if quick == "PDF 원본 맞춤" else None
        mode = self.scope_mode.get()
        wants_layout = (re.search(r"원본|pdf", text, re.I)
                        and re.search("비슷|같|처럼|대로|동일|맞|재현|배치|문단|정리", text)
                        and not re.search("교정|오탈자|번역|추가|삭제|교체|내용 수정", text))
        if not quick and (mode == "pdf" or (mode != "custom" and wants_layout)):
            layout = "ai"
        continuing = self.preview and self.continue_draft.get()
        previous_design = continuing and " · AI 설계" in self.preview.reply.partition("\n")[0]
        if (previous_design and not quick and mode != "custom"
                and re.search(r"서식|글자|크기|간격|폰트|굵|제목|들여|내어|[0-9]\s*pt|두 단", text, re.I)
                and not re.search("오탈자|번역|추가|삭제|교체|내용 수정", text)):
            layout = "design"
        try:
            if mode == "pdf" and quick in QUICK_ALIGN:
                raise ValueError("바로 정렬할 HWPX 문단은 현재 쪽이나 직접 지정으로 선택하세요.")
            if mode == "custom" and layout:
                raise ValueError("원본 맞춤은 ‘PDF 범위’에서 쪽을 지정하세요. HWPX 문단을 자동으로 찾습니다.")
            layout_options = _layout_options(self.master, pdf) if layout else None
            if layout and mode == "page":
                pages, paras = str(self.pdf_page_number), self._visible_range()
            else:
                pages, paras = self._scope()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        target_label = f"PDF {pages}쪽 · HWPX {paras}번 문단" if pages else "문서 전체"
        if layout:
            target_label = (f"PDF {pages}쪽" if pages else "PDF 전체") + " · 본문 자동 대조"
            if mode == "pdf":
                first = numbers_for(pages, self.pdf_page_count)[0]
                if first != self.pdf_page_number:
                    self.page.set(str(first))
                    self._show_page()
        # Rebuild the same layout from its stable source. The last preview
        # contains new column controls and no longer has the original spans.
        self.redesign = bool(continuing and layout in ("design", "ai")
                             and (previous_design or any(c.columns for c in self.preview.changes))
                             and pages == getattr(self, "preview_pages", None))
        if self.redesign:
            hwpx, paras, layout = self.preview.source, "", "design"
        examples = self.design_pages.get().strip() if mode == "all" and layout in ("design", "ai") else ""
        self.pending_pages = pages
        provider = PROVIDERS[self.provider.get()]
        self.request_number += 1
        target = Path(self.work.name) / f"AI 편집 미리보기 {self.request_number}.hwpx"
        history = tuple(self.history)
        if not quick:
            self.instruction.delete("1.0", "end")
        self._append(self.chat, f"나 · {target_label}\n{text}\n\n", "left")
        self.chat.see("end")
        self.stream_count = 0
        self.preview_marks.clear()
        self.request_title = f"{target_label} · {text[:80]}"
        self._reset_views("PDF와 본문 대조 중…" if layout else "정렬 중…" if text in QUICK_ALIGN else "AI 응답 대기 중…")
        self.tabs.select(self.after_edit)
        self.stop.clear()
        self.busy = True
        self._buttons()
        self.status.set("대상 문단과 참조 PDF 쪽을 준비합니다.")

        def confirm_scope(span, excerpt):
            response = Queue()
            self.events.put(("confirm", (pages,span,excerpt,response)))
            while not self.stop.is_set():
                try:
                    return response.get(timeout=.1)
                except Empty:
                    pass
            return False

        def report(message):
            self.events.put(("progress", message))
            if layout:
                # Give the native input callback and Tk a turn between CPU-heavy
                # pages. Yield only on the worker, never in the window procedure.
                time.sleep(.001)

        def worker():
            try:
                draft = prepare_preview(pdf, hwpx, target, text, pdf_pages=pages, hwpx_paragraphs=paras,
                                        provider=provider, history=history, stop=self.stop.is_set,
                                        layout=layout, confirm_scope=confirm_scope, layout_options=layout_options,
                                        design_pages=examples,
                                        on_batch=lambda rows: self.events.put(("batch", rows)),
                                        progress=report)
                self.events.put(("result", (text, draft)))
            except Exception as exc:
                self.events.put(("error", ("" if quick else text, str(exc))))

        Thread(target=worker, name="ai-document-edit", daemon=True).start()

    def _stop(self):
        self.stop.set()
        self._buttons()
        self.status.set("현재 AI 응답을 받은 뒤 중지합니다.")

    def _poll(self):
        kind = None
        try:
            # Yield back to the message pump between larger preview batches.
            deadline = time.perf_counter() + .012
            for i in range(8):
                if i and time.perf_counter() >= deadline:
                    break
                kind, value = self.events.get_nowait()
                if kind == "confirm":
                    page,span,excerpt,response = value
                    if span == "AI 편집 설계":
                        detail = (f"{excerpt}\n\n선택한 AI에 위 대표 쪽(최대 6쪽)의 이미지와 해당 HWPX 문단, "
                                  "이번 편집 지시만 보냅니다. 나머지 쪽은 이 PC에서 대조합니다.\n\n"
                                  + ("같은 범위의 직전 초안을 만들기 전 사본에서 이번 지시로 다시 설계합니다.\n"
                                     if self.redesign else "") + "AI 초안을 만들까요?")
                    elif span.startswith("PDF "):
                        detail = (f"{span}\n{excerpt}\n쪽마다 AI를 호출해 시간이 오래 걸릴 수 있습니다."
                                  "\n\n지시문과 이전 대화를 함께 보내 편집할까요?")
                    else:
                        detail = (f"PDF {page}쪽과 일치하는 HWPX 문단을 찾았습니다.\n\n"
                                  f"문단 {span}번\n{excerpt}…\n\n이 문단과 PDF {page}쪽을 AI에 보내 편집할까요?")
                    response.put(not self.stop.is_set() and messagebox.askyesno(
                        "원본과 일치하는 본문 확인", detail, parent=self))
                    continue
                if kind == "batch":
                    if not self.stop.is_set():
                        self._show_changes(value)
                    continue
                if kind == "progress":
                    if not self.stop.is_set():
                        self.status.set(value)
                    continue
                if kind == "hwpx-pages":
                    generation, path, result = value
                    if generation != self.hwpx_index_generation or path != self._input_hwpx():
                        continue
                    if isinstance(result, str):
                        self.hwpx_page_note.set(f"HWPX 쪽 배치를 읽을 수 없습니다. {result}")
                        continue
                    self.hwpx_index = result
                    self.hwpx_index_path = path
                    count = len(result.pages)
                    if self.follow_paragraph:
                        self.hwpx_page_number = next((i for i,rows in enumerate(result.pages,1)
                                                      if any(p.paragraph == self.follow_paragraph for p in rows)),
                                                     self.hwpx_page_number)
                        self.follow_paragraph = None
                    self.hwpx_page.set(str(min(self.hwpx_page_number, count)) if count else "1")
                    self.hwpx_page_note.set(result.mode)
                    self._show_hwpx_page(select_tab=False)
                    self._refresh_paragraph_list()
                    continue
                self.last_failed = True
                self.busy = False
                self._buttons()
                if kind == "error":
                    prompt, message = value
                    self._append(self.chat, f"AI 편집을 완료하지 못했습니다.\n{message}\n\n")
                    self._reset_views(message)
                    if prompt and not self.instruction.get("1.0", "end-1c"):
                        self.instruction.insert("1.0", prompt)
                    self.status.set(message)
                else:
                    self._receive(*value)
                self.chat.see("end")
        except Empty:
            pass
        except Exception:
            from .gui_events import _failure
            _failure(self, f"AI preview {kind}")
            if kind == "confirm":
                # The worker is blocked on a reply. A broken dialog never authorizes transmission.
                self.stop.set()
                value[-1].put(False)
            if kind in ("error", "result"):
                self.busy = False
                self._buttons()
            self.status.set("미리보기 표시 오류 · 저장할 문서와 편집 범위를 확인하세요.")
        finally:
            try:
                if self.winfo_exists():
                    self.after(15 if not self.events.empty() else 80, self._poll)
            except tk.TclError:
                pass  # The editor was closed while a native dialog was active.

    def _reset_views(self, message):
        self.preview_marks.clear()
        for widget in (self.before, self.after_edit):
            self._clear(widget)
            self._append(widget, self.request_title + "\n", "position")
            self._append(widget, message + "\n")
            widget.see("1.0")

    def _show_changes(self, changes):
        if not changes:
            if not self.stream_count:
                self._reset_views("이 구간은 변경 없이 다음 구간을 확인합니다.")
            return
        if not self.stream_count:
            self._reset_views("")
        from .pdf_catalog import catalog_names
        from .pdf_entries import name_span
        for widget, side in ((self.before, "before"), (self.after_edit, "after")):
            widget.configure(state="normal")
            try:
                for change in changes:
                    pages = change.source_pages
                    prefix = ""
                    if pages:
                        label = str(pages[0]) if len(pages)==1 else f"{pages[0]}–{pages[-1]}"
                        prefix = f"PDF {label}쪽 · "
                        position = widget.index("end-1c")
                        for page in pages:
                            self.preview_marks.setdefault(page, {})[widget] = position
                    pieces = [f"{prefix}원본 {change.start}–{change.end}번 문단\n", ("position",)]
                    rows = getattr(change, side)
                    if side == "after" and change.columns:
                        from .gui_columns_preview import insert_columns
                        widget.insert("end", *pieces)
                        insert_columns(widget, change)
                        continue
                    if not rows:
                        pieces.extend(("문단 삭제\n", ("position",)))
                    for p in rows:
                        align = p.alignment.lower()
                        tag = align if align in ("center","right") else "left"
                        if not p.style.startswith("원본 "):
                            pieces.extend((p.text+"\n", (tag,)))
                            continue
                        role = p.style.split()[1]
                        tag = self._preview_style(widget, role, tag)
                        spans = (name_span(p.text) if role == "약물" else
                                 catalog_names(p.text) if role == "목록" else ())
                        i = 0
                        for start, end in spans:
                            if start > i:
                                pieces.extend((p.text[i:start], (tag,)))
                            pieces.extend((p.text[start:end], (tag, tag+" 강조")))
                            i = end
                        pieces.extend((p.text[i:]+"\n", (tag,)))
                    widget.insert("end", *pieces)
            finally:
                widget.configure(state="disabled")
        self.stream_count += len(changes)

    def _preview_style(self, widget, role, align):
        tag = f"문단 {role} {align}"
        if (widget, tag) not in self.style_fonts:
            face = tkfont.Font(root=self, font=widget.cget("font"))
            point = {"약물":14, "주해":11, "계속":11, "제목":16, "소제목":14}.get(role, 12)
            face.configure(size=point, weight="bold" if "제목" in role else "normal")
            bold = face.copy()
            bold.configure(weight="bold")
            self.style_fonts[widget, tag] = face, bold
            indent = face.measure("가가") if role in ("약물", "본문", "주해") else 0
            widget.tag_configure(tag, font=face, justify=align, lmargin1=indent,
                                 rmargin=36 if align=="right" else 0, spacing1=5, spacing2=3)
            widget.tag_configure(tag+" 강조", font=bold)
            if role == "목록":
                def resize(width):
                    widget.tag_configure(tag, tabs=(max(130, round((width-24)*.525)), "left"))
                resize(widget.winfo_width())
                widget.bind("<Configure>", lambda event: resize(event.width), add="+")
        return tag

    def _receive(self, prompt, draft):
        if self.stop.is_set():
            self._reset_views("요청을 중지했습니다.")
            draft.path.unlink(missing_ok=True)
            self.status.set("미리보기 요청을 중지했습니다.")
            return
        reply = draft.reply or "편집 결과를 확인했습니다."
        self.history.extend(({"role": "user", "text": prompt},
                             {"role": "assistant", "text": reply[:4000]}))
        label = "원본 맞춤" if "· 로컬 처리" in reply and draft.changes and draft.changes[0].source_pages else "AI"
        self._append(self.chat, f"{label}\n{reply}\n")
        if draft.warnings:
            self._append(self.chat, "\n".join(f"• {item}" for item in draft.warnings) + "\n")
        self._append(self.chat, "\n")
        if draft.skipped_edits and not (draft.changes and draft.changes[0].source_pages):
            self._append(self.chat, f"원문을 유지한 편집 {draft.skipped_edits}건이 있습니다. 위의 문단 번호를 확인하세요.\n")
        if not draft.changes:
            self._reset_views("변경된 문단이 없습니다.\n" + reply)
            self.status.set("원문을 유지했습니다. 채팅에서 문단 번호를 확인하세요." if draft.skipped_edits
                            else "이 요청에서 적용할 문단 변경이 없습니다.")
            return
        self.last_failed = False
        self.preview = draft
        self._unsaved = True
        self.preview_pages = getattr(self, "pending_pages", None)
        if " · AI 설계" in reply.splitlines()[0]:
            self._clear(self.plan_view)
            self._append(self.plan_view, "AI 설계안 · 대표 쪽 분석\n", "position")
            for line in reply.splitlines():
                tag = ("plan-heading" if re.match(r"PDF \d+쪽 ·", line)
                       else "plan-check" if line.startswith("확인할 부분") else "left")
                self._append(self.plan_view, line + "\n", tag)
            self._append(self.plan_view, "‘미리보기’에서 결과를 확인하고 아래에 수정 지시를 입력하세요.")
            self.plan_view.see("1.0")
            self.tabs.select(self.plan_view)
        else:
            self._clear(self.plan_view)
        self._buttons()
        if self.continue_draft.get():
            self.follow_paragraph = draft.changes[0].start
            self._load_hwpx_pages()
        if not self.stream_count:
            self._show_changes(draft.changes)
        if draft.changes[0].source_pages:
            self.status.set(reply.splitlines()[0] + (" · 보류 사유는 채팅에서 확인하세요." if draft.warnings
                                                   else " · 새 HWPX로 저장할 수 있습니다."))
        elif draft.skipped_edits:
            self.status.set(f"변경 구간 {len(draft.changes):,}개 · 원문 유지 {draft.skipped_edits}건 · 채팅에서 문단 번호를 확인하세요.")
        else:
            self.status.set(f"변경 구간 {len(draft.changes):,}개 · 편집 전후를 확인하고 새 HWPX로 저장하세요.")

    def _open(self):
        if self.preview:
            from .gui import open_path
            try:
                open_path(self.preview.path)
            except OSError as exc:
                messagebox.showerror("미리보기 HWPX", str(exc), parent=self)

    def _save(self):
        if self.busy or not self.preview:
            return
        directory = Path(self.output_directory or Path(self.hwpx.get()).parent)
        if not directory.is_dir():
            directory = Path(self.hwpx.get()).parent
        base_name = Path(self.hwpx.get()).stem + " - AI 편집"
        suggestion = next_document_path(directory, base_name + ".hwpx", ".hwpx")
        file = filedialog.asksaveasfilename(parent=self, initialdir=directory, initialfile=suggestion.name,
                                            defaultextension=".hwpx", filetypes=[("HWPX", "*.hwpx")])
        if not file:
            return
        try:
            path = self.preview.save(file)
        except (ValueError, OSError) as exc:
            messagebox.showerror("새 HWPX 저장", str(exc), parent=self)
            return
        self._unsaved = False
        self.status.set(f"저장 완료 · {path}")
        if self.on_saved:
            self.on_saved(self.pdf.get(), path)

    def _may_discard(self):
        return not self._unsaved or messagebox.askyesno(
            "AI 문서 편집", "새 HWPX로 저장하지 않은 미리보기가 있습니다. 이 미리보기를 버릴까요?",
            default="no", parent=self)

    def _close(self):
        if self.busy:
            self._stop()
            return False
        if not self._may_discard():
            return False
        self.work.cleanup()
        self.destroy()
        return True
