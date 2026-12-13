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
from .state import public_root, target_pages

_SCOPE = ("지정한 PDF 쪽의 원본 이미지와 해당 쪽의 OCR 영역 번호 및 본문·제목·설명문, "
          "배치 설계 지시문만 전송합니다.")


_BODY_CHOICES = tuple(n / 2 for n in range(18, 31))
_LINE_CHOICES = range(140, 201)


@dataclass(frozen=True)
class Publication:
    body: float = 11.5
    line: int = 165
    review: bool = False

    @classmethod
    def read(cls, app):
        cfg = app.cfg
        body = cfg.get("hwpx_body_pt")
        line = cfg.get("hwpx_line_percent")
        return cls(body if body in _BODY_CHOICES else cls.body,
                   line if type(line) is int and line in _LINE_CHOICES else cls.line,
                   cfg.get("hwpx_publication_review_colors") is True)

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


def edit_publication(app):
    """Commit typography preferences only on Save. No OCR or AI is started."""
    from .gui import write_config
    current = Publication.read(app)
    win = tk.Toplevel(app)
    win.title("출판용 편집 서식")
    win.transient(app)
    frame = ttk.Frame(win, padding=16)
    frame.pack(fill="both", expand=True)
    body = tk.StringVar(win, f"{current.body:g}")
    line = tk.StringVar(win, str(current.line))
    review = tk.BooleanVar(win, current.review)
    ttk.Label(frame, text="출판용 편집과 AI 편집 설계에 적용합니다.").grid(
        row=0, columnspan=3, sticky="w", pady=(0, 8))
    for i, (label, variable, choices, unit) in enumerate((
            ("본문 크기", body, tuple(f"{n:g}" for n in _BODY_CHOICES), "pt"),
            ("줄 간격", line, tuple(map(str, _LINE_CHOICES)), "%")), 1):
        ttk.Label(frame, text=label).grid(row=i, column=0, sticky="w", pady=4)
        ttk.Combobox(frame, textvariable=variable, values=choices, state="readonly",
                     width=8, height=10).grid(row=i, column=1, padx=(12, 6), pady=4)
        ttk.Label(frame, text=unit).grid(row=i, column=2, sticky="w")
    ttk.Checkbutton(frame, text="검수 색 표시", variable=review).grid(row=3, columnspan=3, sticky="w", pady=(8, 2))
    ttk.Label(frame, text="기본은 검은 글씨입니다. 켜면 책별·공통 검수 색 설정을 따릅니다.\n"
              "판독과 교정 기록은 그대로 보존합니다.", wraplength=app.px(360), justify="left").grid(
                  row=4, columnspan=3, sticky="w")
    buttons = ttk.Frame(frame)
    buttons.grid(row=5, columnspan=3, sticky="ew", pady=(14, 0))

    def reset():
        body.set(f"{Publication.body:g}")
        line.set(str(Publication.line))
        review.set(Publication.review)

    def save():
        old = app.cfg.copy()
        app.cfg.update(hwpx_body_pt=float(body.get()), hwpx_line_percent=int(line.get()),
                       hwpx_publication_review_colors=bool(review.get()))
        try:
            write_config(app)
        except OSError as exc:
            app.cfg.update(old)
            messagebox.showerror(win.title(), f"서식을 저장하지 못했습니다.\n{exc}", parent=win)
            return
        win.destroy()

    ttk.Button(buttons, text="기본값", command=reset).pack(side="left")
    ttk.Button(buttons, text="저장", command=save).pack(side="right")
    ttk.Button(buttons, text="취소", command=win.destroy).pack(side="right", padx=6)
    win.bind("<Escape>", lambda event: win.destroy())
    win.grab_set()


def restriction(app):
    """Return the active output constraint, without touching saved book choices."""
    if vars(app).get("_active_input") == 2 or Path(app.pdf()).suffix.lower() != ".pdf":
        return "PDF 전용"
    if app.mode_key() == "vertical":
        return "세로쓰기"
    rules = vars(app).get("_hwpx_output_rules", {})
    if rules.get("hwpx_original_text"):
        return "원문 유지"
    if not rules.get("hwpx_source_typography", True):
        return "원본 서식 꺼짐"
    if app.layout_key() != "auto" and (app.v_template.get().strip() or app.preset_ref() != DEFAULT_PRESET):
        return "책별 양식·규칙"
    return ""


def enabled(app):
    flag = vars(app).get("v_hwpx_auto_layout")
    return (flag is not None and flag.get() and app.layout_key() in ("flow", "auto")
            and not restriction(app))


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
    status = {"source": "원본 배치", "page": "쪽별 대조"}.get(layout, "기본 서식")
    if blocked:
        status = blocked
    app.b_hwpx_export.configure(text="HWPX로 출력" if active or not app.pdf() else f"HWPX로 출력 · {status}")


def add_controls(app, parent):
    from .gui import Tip

    def toggle():
        value = app.v_layout_active.get()
        if value and app.layout_key() in ("source", "page"):
            app.v_layout.set(LAYOUT_LABELS["flow"])
        app.v_hwpx_auto_layout.set(value)
        sync_controls(app)

    frame = tk.Frame(parent, bg=app.colors["PANEL"])
    frame.pack(fill="x", pady=(app.px(4), 0))
    app.v_layout_active = tk.BooleanVar(app)
    app.b_layout_check = ttk.Checkbutton(frame, text="출판용 편집", variable=app.v_layout_active,
                                         command=toggle)
    app.b_layout_check.pack(side="left")
    app.buttons.append(app.b_layout_check)
    Tip(app.b_layout_check, "OCR 시작과 HWPX 출력에 함께 적용합니다. 이 PC에서 제목·본문·목차·단을 원본에 맞춰 "
        "한글에서 편집할 수 있는 문단으로 정리합니다. [서식]에서 본문 크기와 줄 간격, 검수 색을 정합니다. "
        "원본 배치나 쪽별 대조에서 켜면 편집용 HWPX로 바뀝니다. 양식·책별 규칙과 원문 유지가 우선입니다.", app)
    app.b_layout_format = app._btn(frame, "서식…", lambda: edit_publication(app), style="Link.TButton",
                                   tip="출판용 HWPX에 쓸 본문 크기, 줄 간격, 검수 색을 저장합니다.")
    app.b_layout_format.pack(side="left", padx=(app.px(6), 0))
    app.b_layout_ai = app._btn(frame, "AI 편집 설계…", lambda: request_layout(app), style="Link.TButton",
                                tip="이번 한 번만 직접 고른 PDF 쪽으로 AI에 배치를 요청합니다. 전송 전에 확인합니다.")
    app.b_layout_ai.pack(side="right")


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


def request_layout(app):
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
    win.title("출판용 HWPX · 이번 문서의 AI 편집 설계")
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
    ttk.Label(frame, text="대표 PDF 쪽을 직접 지정하세요. 최대 6쪽  ·  예) 9, 32-33").pack(anchor="w", pady=(8, 3))
    pages = ttk.Entry(frame)
    pages.pack(fill="x")
    publication = Publication.read(app)
    ttk.Label(frame, text=f"출판용 서식  ·  본문 {publication.body:g} pt  ·  줄 간격 {publication.line}%").pack(
        anchor="w", pady=(10, 0))
    ttk.Label(frame, text="편집 지시문 (선택)  ·  최대 1,200자  ·  비우면 기본 지시문 사용").pack(anchor="w", pady=(8, 3))
    if sys.platform == "win32":
        from .windows_prompt import WindowsPrompt
        instruction = WindowsPrompt(frame, lambda: submit())
    else:
        from tkinter.scrolledtext import ScrolledText
        instruction = ScrolledText(frame, height=4, width=46, wrap="word", undo=True)
    instruction.pack(fill="x")
    ttk.Label(frame, text=_SCOPE + "\n설계는 이번 출력에만 적용하며 전송 설정은 저장하지 않습니다.",
              wraplength=wrap, justify="left").pack(anchor="w", pady=10)

    def submit():
        if app.running or source != app.pdf() or restriction(app) or app.layout_key() not in ("flow", "auto"):
            win.destroy()
            return
        try:
            prompt = instruction.get("1.0", "end-1c").strip()
            if len(prompt) > 1200:
                raise ValueError("편집 지시문을 1,200자 이내로 줄여 주세요.")
            allowed = set(target_pages(source, app.v_pages.get()))
            existing = reuse.get()
            if existing:
                allowed.intersection_update(recorded_pages(folder))
            scope = representative_pages(pages.get(), allowed)
        except (ValueError, RuntimeError, OSError) as exc:
            messagebox.showerror(win.title(), str(exc), parent=win)
            return
        request = DesignRequest(providers[provider.get()], scope, prompt, publication)
        output = app.v_pages.get().strip() or "전체"
        mode = "저장된 판독 사용" if existing else "로컬 OCR"
        if not messagebox.askyesno(
                "지정한 쪽만 AI로 전송할까요?",
                f"원본 PDF  {source}\n작업  {mode} · 출력 범위 {output}\n"
                f"AI 연결  {provider.get()}\n전송할 PDF 쪽  {scope}\n\n"
                f"{_SCOPE}"
                f"\n\n설계 지시문\n{prompt or PROMPT}\n\n"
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
