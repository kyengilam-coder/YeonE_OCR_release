"""Local HWPX layout controls and a deliberately single-run AI design request."""
from pathlib import Path
import re
import tkinter as tk
from tkinter import messagebox, ttk

from .book_output import LAYOUT_LABELS
from .gui_run_start import recorded_pages
from .presets import DEFAULT_PRESET
from .state import public_root, target_pages

_SCOPE = ("지정한 PDF 쪽의 원본 이미지와 해당 쪽의 OCR 영역 번호 및 본문·제목·설명문, "
          "배치 설계 지시문만 전송합니다.")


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
    app.b_layout_check = ttk.Checkbutton(frame, text="편집본 자동 정리", variable=app.v_layout_active,
                                         command=toggle)
    app.b_layout_check.pack(side="left")
    app.buttons.append(app.b_layout_check)
    Tip(app.b_layout_check, "OCR 시작과 HWPX 출력에 함께 적용합니다. 원본 PDF에 맞춰 제목·문단·단을 이 PC에서 정리합니다. "
        "원본 배치나 쪽별 대조에서 켜면 편집용 HWPX로 바뀝니다. 양식·책별 규칙과 원문 유지가 우선입니다.", app)
    app.b_layout_ai = app._btn(frame, "AI 설계…", lambda: request_layout(app), style="Link.TButton",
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
    from .automatic_output import PROMPT
    source = app.pdf()
    options = app._build_opts()
    if "--split" in options and options[options.index("--split") + 1] != "0":
        messagebox.showerror("AI 배치 설계", "여러 파일로 나눠 저장할 때는 AI 설계를 사용할 수 없습니다.", parent=app)
        return
    folder = app.selected_result_work()
    saved = recorded_pages(folder)
    providers = {AI_PLAN_LABELS[key]: key for key in ("chatgpt", "claude")}
    win = tk.Toplevel(app)
    win.title("이번 HWPX의 AI 배치 설계")
    win.transient(app)
    frame = ttk.Frame(win, padding=18)
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text=Path(source).name, wraplength=480).pack(anchor="w")
    reuse = tk.BooleanVar(win, bool(saved))
    ttk.Radiobutton(frame, text="현재 결과의 저장된 판독으로 HWPX 만들기", variable=reuse, value=True,
                    state="normal" if saved else "disabled").pack(anchor="w", pady=(10, 0))
    if saved:
        ttk.Label(frame, text=str(public_root(folder)), wraplength=480).pack(anchor="w", padx=20)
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
    ttk.Label(frame, text=_SCOPE + "\n설계는 이번 출력에만 적용하며 전송 설정은 저장하지 않습니다.",
              wraplength=480, justify="left").pack(anchor="w", pady=10)

    def submit():
        if app.running or source != app.pdf() or restriction(app) or app.layout_key() not in ("flow", "auto"):
            win.destroy()
            return
        try:
            allowed = set(target_pages(source, app.v_pages.get()))
            existing = reuse.get()
            if existing:
                allowed.intersection_update(recorded_pages(folder))
            scope = representative_pages(pages.get(), allowed)
        except (ValueError, RuntimeError, OSError) as exc:
            messagebox.showerror(win.title(), str(exc), parent=win)
            return
        dest = providers[provider.get()]
        output = app.v_pages.get().strip() or "전체"
        mode = "저장된 판독 사용" if existing else "로컬 OCR"
        if not messagebox.askyesno(
                "지정한 쪽만 AI로 전송할까요?",
                f"원본 PDF  {source}\n작업  {mode} · 출력 범위 {output}\n"
                f"AI 연결  {provider.get()}\n전송할 PDF 쪽  {scope}\n\n"
                f"{_SCOPE}"
                f"\n\n설계 지시문\n{PROMPT}\n\n"
                "AI 사용량이 차감될 수 있습니다. 이번 한 번만 전송하고 HWPX를 만들까요?",
                parent=win, default=messagebox.NO):
            return
        win.destroy()
        if existing:
            export_records(app, folder=folder, ai_layout=(dest, scope))
        else:
            app.do_run(ai_layout=(dest, scope))

    buttons = ttk.Frame(frame)
    buttons.pack(anchor="e")
    ttk.Button(buttons, text="취소", command=win.destroy).pack(side="left", padx=6)
    ttk.Button(buttons, text="전송 범위 확인…", command=submit).pack(side="left")
    win.bind("<Escape>", lambda event: win.destroy())
    win.grab_set()
    pages.focus_set()


def with_ai(options, request):
    """Enable the explicitly confirmed design for this worker invocation alone."""
    provider, pages = request
    options = [opt for opt in options if opt != "--source-review"]
    for flag in ("--no-context-model", "--hwpx-auto-layout"):
        if flag not in options:
            options.append(flag)
    return [*options, "--hwpx-layout-ai", provider, "--hwpx-layout-pages", pages]
