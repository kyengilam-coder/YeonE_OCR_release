"""Local HWPX layout controls and a deliberately single-run AI design request."""
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
import tkinter as tk
from tkinter import messagebox, ttk

from . import document_format as fmt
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
    extra: dict = field(default_factory=dict)

    @classmethod
    def read(cls, app, draft=None):
        book = fmt.book(draft) if draft is not None else vars(app).get("_book_format", {})
        return cls.from_fields({**fmt.common(vars(app).get("cfg", {})), **book})

    @classmethod
    def from_fields(cls, values):
        return cls(values["body"], values["line"], values["review"],
                   {k: v for k, v in values.items() if k not in fmt.LEGACY})

    def apply(self, options):
        if "--hwpx-publication" not in options:
            if "--hwpx-auto-layout" not in options:
                options.append("--hwpx-auto-layout")
            options.extend(("--hwpx-publication", "--hwpx-body-pt", f"{self.body:g}",
                            "--hwpx-line-percent", str(self.line)))
        if self.extra and "--hwpx-document-format" not in options:
            options.extend(("--hwpx-document-format", json.dumps(self.extra, ensure_ascii=False, separators=(",", ":"))))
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
    """The three quick controls only override fields changed in this book."""

    def __init__(self, parent, app):
        super().__init__(parent)
        self.app = app
        self.body = tk.StringVar(self)
        self.line = tk.StringVar(self)
        self.review = tk.BooleanVar(self)
        self.set_overrides(vars(app).get("_book_format", {}))
        for label, var, choices, unit in (
                ("본문 크기", self.body, tuple(f"{n:g}" for n in BODY_POINTS), "pt"),
                ("줄 간격", self.line, tuple(map(str, LINE_PERCENT)), "%")):
            ttk.Label(self, text=label).pack(side="left")
            ttk.Combobox(self, textvariable=var, values=choices, state="readonly",
                         width=6, height=10).pack(side="left", padx=(6, 3))
            ttk.Label(self, text=unit).pack(side="left", padx=(0, 16))
        ttk.Checkbutton(self, text="검수 색 표시", variable=self.review).pack(side="left")

    def set_overrides(self, overrides):
        self._overrides = dict(overrides)
        self._base = fmt.common(vars(self.app).get("cfg", {}))
        values = {**self._base, **overrides}
        self.body.set(f"{values['body']:g}")
        self.line.set(str(values["line"]))
        self.review.set(values["review"])

    def overrides(self):
        result = dict(self._overrides)
        for key, value in (("body", float(self.body.get())), ("line", int(self.line.get())),
                           ("review", self.review.get())):
            if value != self._base[key] or key in result:
                result[key] = value
        return result

    def get(self):
        return Publication.from_fields({**self._base, **self.overrides()})


def edit_publication(app):
    from .gui_document_format import open_book, open_common
    if pdf_selected(app):
        return open_book(app)
    return open_common(app)


def restriction(app, *, rules=None, mode=None, layout=None):
    """Return the active output constraint, without touching saved book choices."""
    if vars(app).get("_active_input") == 2 or Path(app.pdf()).suffix.lower() != ".pdf":
        return "PDF 전용"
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


def editor_choice(app, requested=None):
    """The subscription that edits the book ("auto" or its name), or "off": also wherever the user keeps AI out of the reading."""
    from .gui import AI_PLAN_LABELS, _label_key
    cfg = vars(app).get("cfg", {})
    held = lambda name, key, usual: vars(app)[name].get() if vars(app).get(name) is not None else cfg.get(key, usual)
    if requested is None:
        requested = "v_hwpx_editor_ai" in vars(app) and app.v_hwpx_editor_ai.get()
    if not requested or editor_blocked(app):
        return "off"
    return _label_key(AI_PLAN_LABELS, held("v_local_ai_plan", "local_ai_plan", "auto")) or "auto"


def outline_options(app, use=True):
    """Options of a PDF made alone: the AI of the settings arranges its bookmarks."""
    editor = editor_choice(app) if use else "off"
    return ["--hwpx-editor-ai", editor] if editor != "off" else []


def editor_blocked(app):
    """Why the AI may not edit under the settings of the reading, or ""."""
    from .gui import OCR_STRATEGY_LABELS, _label_key
    cfg = vars(app).get("cfg", {})
    held = lambda name, key, usual: vars(app)[name].get() if vars(app).get(name) is not None else cfg.get(key, usual)
    strategy = _label_key(OCR_STRATEGY_LABELS, held("v_ocr_strategy", "ocr_strategy", "local-first"))
    if strategy == "local-fast" or strategy in ("local-first", "local-plans") and not held("v_local_ai_review", "local_ai_review", True):
        return "AI를 쓰지 않는 인식 설정"
    if not held("v_local_ai_subscription", "local_ai_subscription", True):
        return "구독 사용 꺼짐"
    return ""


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
    app.b_layout_ai.configure(state="disabled" if locked or blocked or app.mode_key() == "vertical" or layout not in ("flow", "auto") else "normal")
    if "b_editor_ai" in vars(app):
        why = editor_blocked(app)
        app.b_editor_ai.configure(state="disabled" if locked or not active or why else "normal",
                                  text="AI가 문단·제목·원문을 나눠 편집" + (f" ({why})" if why else ""))
    if "b_edit_resume" in vars(app):
        app.b_edit_resume.configure(state="disabled" if locked or not active else "normal")
        app.b_edit_repair.configure(state=app.b_layout_ai.cget("state"))
        app.b_edit_quality.configure(state="disabled" if locked else "normal")
    if "v_layout_look" in vars(app):
        app.v_layout_look.set("source" if layout == "source" else "edition" if active else "")
        app.b_look_edition.configure(state="disabled" if locked or blocked else "normal")
        app.b_look_source.configure(state="disabled" if locked or blocked == "PDF 전용" or app.mode_key() == "vertical" else "normal")
    status = {"source": "원본 모양", "page": "쪽별 대조"}.get(layout, "기본 서식")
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

    def look():
        if app.v_layout_look.get() == "source":
            app.v_layout.set(LAYOUT_LABELS["source"])
            sync_controls(app)
            app._schedule_cards()
        else:
            app.v_layout_active.set(True)
            toggle()

    frame = app._layout_row = tk.Frame(parent, bg=app.colors["PANEL"])
    frame.pack(fill="x", pady=(app.px(6), 0))
    app.v_layout_active = tk.BooleanVar(app)
    app.v_layout_look = tk.StringVar(app)
    app.b_look_edition = ttk.Radiobutton(frame, text="새 책처럼 편집", value="edition", variable=app.v_layout_look, command=look)
    app.b_look_edition.pack(side="left")
    app.b_look_source = ttk.Radiobutton(frame, text="원본 모양 그대로", value="source", variable=app.v_layout_look, command=look)
    app.b_look_source.pack(side="left", padx=(app.px(10), 0))
    app.buttons.extend((app.b_look_edition, app.b_look_source))
    Tip(app.b_look_edition, "기본값입니다. 원본의 줄과 쪽에 매이지 않고 제목·문단·차례·색인·표를 한글 기능으로 새로 짭니다. "
        "짧은 차례와 색인은 원본이 한 단이어도 두 단으로 만듭니다. 편집이 잘 맞지 않는 책은 원본 모양 HWPX도 함께 만듭니다.", app)
    Tip(app.b_look_source, "PDF의 쪽·줄·단 자리를 그대로 흉내 냅니다. 원본과 나란히 대조할 때 알맞습니다. 가로쓰기 PDF에만 쓸 수 있습니다.", app)
    app.b_layout_tools = disclosure(app, frame, "편집 도구", "layout")
    app.b_layout_tools.pack(side="right")
    if "v_hwpx_editor_ai" not in vars(app):
        app.v_hwpx_editor_ai = tk.BooleanVar(app, value=False)
    app._editor_row = tk.Frame(parent, bg=app.colors["PANEL"])
    app._editor_row.pack(fill="x", pady=(app.px(4), 0))
    app.b_editor_ai = ttk.Checkbutton(app._editor_row, text="AI가 문단·제목·원문을 나눠 편집", variable=app.v_hwpx_editor_ai, command=lambda: app._schedule_cards())
    app.b_editor_ai.pack(anchor="w")
    app.buttons.append(app.b_editor_ai)
    Tip(app.b_editor_ai, "읽은 글을 구독 AI에 보내 제목·문단·한문 원문·번역문·낱말 풀이를 나누고, 출판된 책처럼 짭니다. "
        "그림은 보내지 않고, AI는 글자를 고치지 못합니다. 쪽 스무 장에 요청 한 번쯤이며, 답을 저장해 두어 다시 출력할 때는 쓰지 않습니다. "
        "AI를 쓰지 않는 인식 설정이면 PC에서만 편집합니다.", app)
    extra = app._layout_extra = tk.Frame(parent, bg=app.colors["PANEL"])
    app.b_layout_check = ttk.Checkbutton(extra, text="편집 정교화", variable=app.v_layout_active, command=toggle)
    app.b_layout_check.pack(anchor="w", pady=(app.px(6), 0))
    app.buttons.append(app.b_layout_check)
    Tip(app.b_layout_check, "‘새 책처럼 편집’과 같은 설정입니다. 끄면 제목·문단만 간단히 나눈 HWPX를 만듭니다. "
        "[문서 서식]에서 글꼴·문단·용지와 검수 색을 정합니다. 양식·책별 규칙과 원문 유지가 우선입니다.", app)
    first = tk.Frame(extra, bg=app.colors["PANEL"])
    first.pack(fill="x", pady=(app.px(6), app.px(2)))
    app.b_layout_format = app._btn(first, "문서 서식…", lambda: edit_publication(app), style="Link.TButton",
                                   tip="PDF를 열면 이 책에서 바꿀 항목을 정합니다. 공통값은 설정 → 문서 만들기 → 문서 서식에서 바꿀 수 있습니다.")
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

    if app.running or not app._need_pdf() or restriction(app) or app.mode_key() == "vertical" or app.layout_key() not in ("flow", "auto"):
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
        if app.running or source != app.pdf() or restriction(app) or app.mode_key() == "vertical" or app.layout_key() not in ("flow", "auto"):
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
