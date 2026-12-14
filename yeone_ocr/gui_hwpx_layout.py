"""Local HWPX layout controls and a deliberately single-run AI design request."""
from dataclasses import dataclass
from pathlib import Path
import re
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from .book_output import LAYOUT_LABELS
from .gui_run_start import recorded_pages
from .presets import DEFAULT_PRESET
from .state import BODY_POINTS, LINE_PERCENT, public_root, target_pages

_SCOPE = ("지정한 PDF 쪽의 원본 이미지와 해당 쪽의 OCR 영역 번호 및 본문·제목·설명문, "
          "배치 설계 지시문만 전송합니다.")


def pdf_selected(app):
    return (vars(app).get("_active_input", 0) == 0 and "v_hwpx_auto_layout" in vars(app)
            and Path(app.pdf()).suffix.lower() == ".pdf")


@dataclass(frozen=True)
class Publication:
    body: float = 11.5
    line: int = 165
    review: bool = False

    @classmethod
    def read(cls, app):
        return vars(app).get("_book_publication") or cls.from_values(app.cfg)

    @classmethod
    def from_values(cls, cfg):
        body = cfg.get("hwpx_body_pt")
        line = cfg.get("hwpx_line_percent")
        return cls(body if body in BODY_POINTS else cls.body,
                   line if type(line) is int and line in LINE_PERCENT else cls.line,
                   cfg.get("hwpx_publication_review_colors") is True)

    def values(self):
        return dict(hwpx_body_pt=self.body, hwpx_line_percent=self.line,
                    hwpx_publication_review_colors=self.review)

    def apply(self, options):
        if "--hwpx-publication" not in options:
            if "--hwpx-auto-layout" not in options:
                options.append("--hwpx-auto-layout")
            options.extend(("--hwpx-publication", "--hwpx-body-pt", f"{self.body:g}",
                            "--hwpx-line-percent", str(self.line)))
        if not self.review and "--no-highlight" not in options:
            options.append("--no-highlight")


@dataclass(frozen=True)
class DesignRequest:
    provider: str
    pages: str
    instruction: str
    publication: Publication
    repair: bool = False


class TypographyFields(ttk.Frame):
    """Shared fields for the book settings and the main-screen shortcut."""

    def __init__(self, parent, current):
        super().__init__(parent)
        self.body = tk.StringVar(self)
        self.line = tk.StringVar(self)
        self.review = tk.BooleanVar(self)
        self.set(current)
        for label, var, choices, unit in (
                ("본문 크기", self.body, tuple(f"{n:g}" for n in BODY_POINTS), "pt"),
                ("줄 간격", self.line, tuple(map(str, LINE_PERCENT)), "%")):
            ttk.Label(self, text=label).pack(side="left")
            ttk.Combobox(self, textvariable=var, values=choices, state="readonly",
                         width=6, height=10).pack(side="left", padx=(6, 3))
            ttk.Label(self, text=unit).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(self, text="검수 색 표시", variable=self.review).pack(side="left")

    def set(self, value):
        self.body.set(f"{value.body:g}")
        self.line.set(str(value.line))
        self.review.set(value.review)

    def get(self):
        return Publication(float(self.body.get()), int(self.line.get()), self.review.get())


def edit_publication(app):
    """Edit the selected PDF, or the defaults when no PDF is open."""
    from .gui import write_config
    source = app.pdf() if pdf_selected(app) else None
    win = tk.Toplevel(app)
    win.title("편집 정교화 · 서식")
    win.transient(app)
    frame = ttk.Frame(win, padding=16)
    frame.pack(fill="both", expand=True)
    scope = f"이 책에만 적용  ·  {Path(source).name}" if source else "새 책과 서식이 저장되지 않은 PDF의 기본값"
    ttk.Label(frame, text=scope, wraplength=app.px(440)).pack(anchor="w", pady=(0, 12))
    fields = TypographyFields(frame, Publication.read(app))
    fields.pack(anchor="w")
    ttk.Label(frame, text="편집 정교화와 AI 편집 설계에 적용합니다. 검수 색을 끄면 검은 글씨로 출력합니다."
              " 판독과 교정 기록은 그대로 남습니다.", wraplength=app.px(430), justify="left").pack(anchor="w", pady=10)
    buttons = ttk.Frame(frame)
    buttons.pack(fill="x", pady=(4, 0))

    def save():
        selected = fields.get()
        if source:
            if not pdf_selected(app) or source != app.pdf() or app.running:
                messagebox.showerror(win.title(), "원래 PDF를 선택하고 작업이 끝난 뒤 저장하세요.", parent=win)
                return
            previous = vars(app).get("_book_publication")
            app._book_publication = selected
            if not app._save_book(create=True):
                app._book_publication = previous
                messagebox.showerror(win.title(), "책별 서식을 저장하지 못했습니다. 결과 폴더를 확인하세요.", parent=win)
                return
            dialog = vars(app).get("_rule_generation_dialog")
            if dialog is not None and dialog.winfo_exists():
                dialog.form.typography.set(selected)
        else:
            old = app.cfg.copy()
            app.cfg.update(selected.values())
            try:
                write_config(app)
            except OSError as exc:
                app.cfg = old
                messagebox.showerror(win.title(), f"기본 서식을 저장하지 못했습니다.\n{exc}", parent=win)
                return
        win.destroy()

    ttk.Button(buttons, text="기본값", command=lambda: fields.set(Publication())).pack(side="left")
    ttk.Button(buttons, text="저장", command=save).pack(side="right")
    ttk.Button(buttons, text="취소", command=win.destroy).pack(side="right", padx=6)
    win.bind("<Escape>", lambda event: win.destroy())
    win.grab_set()


def restriction(app, *, rules=None, mode=None, layout=None):
    """Return the active output constraint, without touching saved book choices."""
    if vars(app).get("_active_input") == 2 or Path(app.pdf()).suffix.lower() != ".pdf":
        return "PDF 전용"
    if (mode or app.mode_key()) == "vertical":
        return "세로쓰기"
    if rules is None:
        rules = vars(app).get("_hwpx_output_rules", {})
    if rules.get("hwpx_original_text"):
        return "원문 유지"
    if not rules.get("hwpx_source_typography", True):
        return "원본 서식 꺼짐"
    if (layout or app.layout_key()) != "auto" and (app.v_template.get().strip() or app.preset_ref() != DEFAULT_PRESET):
        return "책별 양식·규칙"
    return ""


def enabled(app, *, rules=None, mode=None, layout=None, requested=None):
    flag = vars(app).get("v_hwpx_auto_layout")
    if requested is None:
        requested = flag is not None and flag.get()
    return (requested and (layout or app.layout_key()) in ("flow", "auto")
            and not restriction(app, rules=rules, mode=mode, layout=layout))


def sync_controls(app):
    if "b_layout_check" not in vars(app):
        return
    layout = app.layout_key()
    blocked = restriction(app) if app.pdf() else ""
    locked = not app.pdf() or app.running or vars(app).get("_planning")
    active = app.v_hwpx_auto_layout.get() and layout in ("flow", "auto") and not blocked
    app.v_layout_active.set(active)
    app.b_layout_check.configure(state="disabled" if locked or blocked else "normal")
    app.b_layout_format.configure(state="disabled" if app.running or vars(app).get("_planning") else "normal")
    app.b_layout_ai.configure(state="disabled" if locked or blocked or layout not in ("flow", "auto") else "normal")
    if "b_edit_resume" in vars(app):
        app.b_edit_resume.configure(state="disabled" if locked or not active else "normal")
        app.b_edit_repair.configure(state=app.b_layout_ai.cget("state"))
        app.b_edit_quality.configure(state="disabled" if locked else "normal")
    status = {"source": "원본 배치", "page": "쪽별 대조"}.get(layout, "기본 서식")
    if blocked:
        status = blocked
    app.b_hwpx_export.configure(text="HWPX로 출력" if active or not app.pdf() or blocked == "PDF 전용" else f"HWPX로 출력 · {status}")


def add_controls(app, parent):
    from .gui import Tip

    def toggle():
        value = app.v_layout_active.get()
        if value and app.layout_key() in ("source", "page"):
            app.v_layout.set(LAYOUT_LABELS["flow"])
        app.v_hwpx_auto_layout.set(value)
        sync_controls(app)
        app._schedule_cards()

    from .gui_workspace import disclosure

    frame = app._layout_row = tk.Frame(parent, bg=app.colors["PANEL"])
    frame.pack(fill="x", pady=(app.px(6), 0))
    app.v_layout_active = tk.BooleanVar(app)
    app.b_layout_check = ttk.Checkbutton(frame, text="편집 정교화", variable=app.v_layout_active,
                                         command=toggle)
    app.b_layout_check.pack(side="left")
    app.buttons.append(app.b_layout_check)
    Tip(app.b_layout_check, "OCR 시작과 HWPX 출력에 함께 적용합니다. 이 PC에서 제목·본문·목차·단을 원본에 맞춰 "
        "한글에서 편집할 수 있는 문단으로 정리합니다. [편집 도구] → [본문 서식]에서 본문 크기와 줄 간격, 검수 색을 정합니다. "
        "원본 배치나 쪽별 대조에서 켜면 편집용 HWPX로 바뀝니다. 양식·책별 규칙과 원문 유지가 우선입니다.", app)
    app.b_layout_tools = disclosure(app, frame, "편집 도구", "layout")
    app.b_layout_tools.pack(side="right")
    extra = app._layout_extra = tk.Frame(parent, bg=app.colors["PANEL"])
    first = tk.Frame(extra, bg=app.colors["PANEL"])
    first.pack(fill="x", pady=(app.px(6), app.px(2)))
    app.b_layout_format = app._btn(first, "본문 서식…", lambda: edit_publication(app), style="Link.TButton",
                                   tip="PDF를 열면 이 책에만 저장합니다. 원본을 고르기 전에는 새 책의 기본 서식을 정합니다.")
    app.b_layout_format.pack(side="left", expand=True)
    app.b_layout_ai = app._btn(first, "AI 편집 설계…", lambda: request_layout(app), style="Link.TButton",
                                tip="이번 한 번만 직접 고른 PDF 쪽으로 AI에 배치를 요청합니다. 전송 전에 확인합니다.")
    app.b_layout_ai.pack(side="right", expand=True)
    tools = tk.Frame(extra, bg=app.colors["PANEL"])
    tools.pack(fill="x", pady=(0,app.px(4)))
    for attr,label,command,tip in (
            ("b_edit_resume", "편집 이어하기", lambda: resume_edit(app),
             "현재 결과의 판독과 저장된 쪽별 편집을 불러옵니다. 외부 AI에 다시 보내지 않습니다."),
            ("b_edit_repair", "AI 자동 보완…", lambda: request_layout(app,repair=True),
             "전송을 허용한 쪽 가운데 문단·제목·그림·참고문헌 대조가 필요한 곳만 AI로 보완합니다."),
            ("b_edit_quality","편집 결과", lambda: show_quality(app),
             "최근 HWPX의 쪽별 편집 적용, 보완 및 확인 필요 목록을 엽니다.")):
        button = app._btn(tools,label,command,style="Link.TButton",tip=tip)
        button.pack(side="left",expand=True)
        setattr(app,attr,button)


def show_quality(app):
    from .gui import ResultNavigation
    file = ResultNavigation._result_file(app,'.hwpx')
    report = file.with_name(file.stem+"_quality.html") if file else None
    if report and report.is_file():
        app._open_result(report)
    else:
        messagebox.showinfo("편집 결과","현재 결과에 편집 정교화 보고서가 없습니다.",parent=app)


def resume_edit(app):
    from .gui_document_actions import export_records
    if app.running or not app._need_pdf() or not enabled(app):
        return
    folder = Path(app.selected_result_work())
    if not recorded_pages(folder):
        messagebox.showinfo("편집 이어하기","현재 결과에서 OCR 기록을 찾지 못했습니다. 먼저 OCR을 실행하세요.",parent=app)
        return
    if not (folder/"publication-progress"/"pages.sqlite3").is_file():
        if not messagebox.askyesno("편집 이어하기","저장된 쪽별 편집이 없습니다. 기존 OCR로 편집 정교화를 시작할까요?",
                                   parent=app, default=messagebox.NO):
            return
    export_records(app,folder=folder,resume=True)


def repair_pages(spec, allowed):
    from .reflow_range import numbers_for
    if not spec.strip() or not allowed:
        raise ValueError("AI 전송을 허용할 원본 PDF 쪽을 입력하세요.")
    values = set(numbers_for(spec,max(allowed)))
    if not values or not values.issubset(allowed):
        raise ValueError("이번에 출력할 범위 중 판독 가능한 쪽만 지정하세요.")
    return sorted(values)


def page_spec(values):
    from itertools import groupby
    fields = []
    for _, items in groupby(enumerate(sorted(set(values))),lambda item:item[1]-item[0]):
        group = [v for _,v in items]
        fields.append(f"{group[0]}-{group[-1]}" if len(group)>1 else str(group[0]))
    return ",".join(fields)


def representative_pages(spec, allowed):
    """Do not silently expand a blank range, truncate invalid input, or infer extra pages."""
    selected = set()
    for part in spec.split(","):
        match = re.fullmatch(r"\s*([0-9]{1,7})(?:\s*[-–]\s*([0-9]{1,7}))?\s*", part)
        if not match:
            raise ValueError("대표 PDF 쪽을 직접 입력하세요. 예) 9, 32-33")
        start, end = int(match[1]), int(match[2] or match[1])
        if start < 1 or end < start or end - start >= 6:
            raise ValueError("대표 쪽은 1쪽부터 오름차순으로 최대 6쪽까지 지정하세요.")
        selected.update(range(start, end + 1))
    if len(selected) > 6:
        raise ValueError("대표 쪽은 최대 6쪽까지 지정하세요.")
    if not selected.issubset(allowed):
        raise ValueError("대표 쪽 모두 이번 출력 범위 안에 있어야 합니다. 기존 판독을 쓰면 해당 쪽의 기록도 필요합니다.")
    return ",".join(map(str, sorted(selected)))


def request_layout(app, *, repair=False):
    """Collect scope in this dialog only. Ordinary runs never consult an AI preference."""
    from .gui import AI_PLAN_LABELS
    from .gui_document_actions import export_records

    if app.running or not app._need_pdf() or restriction(app) or app.layout_key() not in ("flow", "auto"):
        return
    from .publication_design import PROMPT
    source = app.pdf()
    options = app._build_opts()
    if "--split" in options and options[options.index("--split") + 1] != "0":
        messagebox.showerror("AI 배치 설계", "여러 파일로 나눠 저장할 때는 AI 설계를 사용할 수 없습니다.", parent=app)
        return
    folder = app.selected_result_work()
    saved = recorded_pages(folder)
    providers = {AI_PLAN_LABELS[key]: key for key in ("chatgpt", "claude")}
    win = tk.Toplevel(app)
    win.title("편집 정교화 · AI 자동 보완" if repair else "편집 정교화 · 이번 문서의 AI 편집 설계")
    win.transient(app)
    frame = ttk.Frame(win, padding=16)
    frame.pack(fill="both", expand=True)
    wrap = min(app.px(510), app.winfo_screenwidth() - 100)
    ttk.Label(frame, text=Path(source).name, wraplength=wrap).pack(anchor="w")
    reuse = tk.BooleanVar(win, bool(saved))
    ttk.Radiobutton(frame, text="현재 결과의 저장된 판독으로 HWPX 만들기", variable=reuse, value=True,
                    state="normal" if saved else "disabled").pack(anchor="w", pady=(10, 0))
    if saved:
        ttk.Label(frame, text=str(public_root(folder)), wraplength=wrap - 40).pack(anchor="w", padx=20)
    ttk.Radiobutton(frame, text="기본 작업에서 로컬 OCR 후 HWPX 만들기", variable=reuse, value=False).pack(anchor="w")
    row = ttk.Frame(frame)
    row.pack(fill="x", pady=(12, 4))
    provider = tk.StringVar(win, next(iter(providers)))
    ttk.Label(row, text="AI 연결").pack(side="left")
    ttk.Combobox(row, width=24, state="readonly", textvariable=provider,
                 values=tuple(providers)).pack(side="left", padx=10)
    hint = ("전송을 허용할 PDF 쪽  ·  예) 18-19, 110" if repair else
            "대표 PDF 쪽을 직접 지정하세요. 최대 6쪽  ·  예) 9, 32-33")
    ttk.Label(frame, text=hint).pack(anchor="w", pady=(8, 3))
    pages = ttk.Entry(frame)
    pages.pack(fill="x")
    publication = Publication.read(app)
    ttk.Label(frame, text=f"편집 정교화 서식  ·  본문 {publication.body:g} pt  ·  줄 간격 {publication.line}%").pack(
        anchor="w", pady=(10, 0))
    if repair:
        def select_all():
            try:
                scope = set(target_pages(source,app.v_pages.get()))
            except (ValueError, RuntimeError, OSError) as exc:
                messagebox.showerror(win.title(), str(exc), parent=win)
                return
            if reuse.get():
                scope.intersection_update(saved)
            pages.delete(0,"end")
            pages.insert(0,page_spec(scope))
        ttk.Button(frame,text="출력 범위 전체 입력",command=select_all).pack(anchor="w",pady=(6,4))
        ttk.Label(frame,text="지정 범위에서 문단 경계·제목·그림 설명·참고문헌을 대조해야 하는 쪽만 선별합니다. "
                  "확인되지 않은 답은 적용하지 않습니다. 한글에서 직접 수정한 내용은 새 출력본에 포함되지 않습니다.",
                  wraplength=wrap,justify="left").pack(anchor="w")
    else:
        ttk.Label(frame, text="편집 지시문 (선택)  ·  최대 1,200자  ·  비우면 기본 지시문 사용").pack(anchor="w", pady=(8, 3))
    if repair:
        instruction = None
    elif sys.platform == "win32":
        from .windows_prompt import WindowsPrompt
        instruction = WindowsPrompt(frame, lambda: submit())
    else:
        from tkinter.scrolledtext import ScrolledText
        instruction = ScrolledText(frame, height=4, width=46, wrap="word", undo=True)
    if instruction is not None:
        instruction.pack(fill="x")
    scope_info = ("원본 쪽 이미지와 같은 쪽의 OCR 문구·영역 번호, 문단 구분 지시만 보냅니다." if repair else _SCOPE)
    ttk.Label(frame, text=scope_info + "\n전송 동의는 이번 출력에만 적용합니다.",
              wraplength=wrap, justify="left").pack(anchor="w", pady=10)

    def submit():
        if app.running or source != app.pdf() or restriction(app) or app.layout_key() not in ("flow", "auto"):
            win.destroy()
            return
        try:
            prompt = instruction.get("1.0", "end-1c").strip() if instruction is not None else ""
            if len(prompt) > 1200:
                raise ValueError("편집 지시문을 1,200자 이내로 줄여 주세요.")
            allowed = set(target_pages(source, app.v_pages.get()))
            existing = reuse.get()
            if existing:
                allowed.intersection_update(recorded_pages(folder))
            if repair:
                selected = repair_pages(pages.get(),allowed)
                scope = page_spec(selected)
            else:
                scope = representative_pages(pages.get(), allowed)
        except (ValueError, RuntimeError, OSError) as exc:
            messagebox.showerror(win.title(), str(exc), parent=win)
            return
        request = DesignRequest(providers[provider.get()], scope, prompt, publication,repair)
        output = app.v_pages.get().strip() or "전체"
        mode = "저장된 판독 사용" if existing else "로컬 OCR"
        details = (f"이 범위에서 최대 {len(selected)}쪽, 쪽당 한 번씩 보완을 요청합니다.\n{scope_info}" if repair
                   else f"{_SCOPE}\n\n설계 지시문\n{prompt or PROMPT}")
        if not messagebox.askyesno(
                "지정한 쪽만 AI로 전송할까요?",
                f"원본 PDF  {source}\n작업  {mode} · 출력 범위 {output}\n"
                f"AI 연결  {provider.get()}\n전송할 PDF 쪽  {scope}\n\n"
                f"{details}\n\n"
                "AI 사용량이 차감될 수 있습니다. 이번 한 번만 전송하고 HWPX를 만들까요?",
                parent=win, default=messagebox.NO):
            return
        win.destroy()
        if existing:
            export_records(app, folder=folder, ai_layout=request)
        else:
            app.do_run(ai_layout=request)

    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e")
    ttk.Button(buttons, text="취소", command=win.destroy).pack(side="left", padx=6)
    ttk.Button(buttons, text="전송 범위 확인…", command=submit).pack(side="left")
    win.bind("<Escape>", lambda event: win.destroy())
    win.grab_set()
    pages.focus_set()


def with_ai(options, request):
    """Enable the explicitly confirmed design for this worker invocation alone."""
    options = [opt for opt in options if opt != "--source-review"]
    request.publication.apply(options)
    if "--no-context-model" not in options:
        options.append("--no-context-model")
    if getattr(request,"repair",False):
        return [*options, "--hwpx-resume", "--hwpx-repair-ai", request.provider,
                "--hwpx-repair-pages", request.pages]
    if request.instruction:
        # The equals form also keeps leading dashes and option-like prose literal.
        options.append("--hwpx-design-instruction=" + request.instruction)
    return [*options, "--hwpx-layout-ai", request.provider, "--hwpx-layout-pages", request.pages]


def log_command(argv):
    """Keep free-form document excerpts out of the GUI and diagnostics logs."""
    flag = "--hwpx-design-instruction"
    visible = []
    for i, arg in enumerate(argv):
        if i and argv[i-1] == flag:
            arg = "…"
        elif arg.startswith(flag + "="):
            arg = flag + "=…"
        visible.append(arg)
    return " ".join(visible)
