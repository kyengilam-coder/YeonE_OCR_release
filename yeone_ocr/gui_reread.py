"""「다시 읽기…」: the pages whose text looks wrong are read again by the subscription AI."""
from __future__ import annotations
import json
import tkinter as tk
from tkinter import ttk, messagebox


def broken_pages(work_dir) -> list[int]:
    """The pages of this result that came out garbled, from the records alone."""
    from .garbled import garbled_pages
    records = []
    for path in sorted((work_dir / "readings").glob("p*.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            if record.get("merged") and isinstance(record.get("pdf_page"), int):
                records.append(record)
        except (OSError, ValueError, AttributeError):
            continue
    return garbled_pages(records)


def command(app, pages: str) -> list[str]:
    from .gui import App
    return (["run", app.pdf(), "--work", str(app.selected_result_work())] + app._read_opts(force=False)
            + App._strategy_opts(app) + ["--pages", pages, "--reread"])


def open_dialog(app, page=None):
    from .garbled import spans
    from .gui import App
    from .pdfio import parse_pages
    if app.running or not app._need_pdf() or not App._result_editors_ready(app, app.pdf()):
        return None
    pdf, P = app.pdf(), app.px
    found = broken_pages(app.selected_result_work())
    window = tk.Toplevel(app, bg=app.colors["PANEL"])
    window.title("쪽 다시 읽기")
    window.transient(app)
    body = tk.Frame(window, bg=app.colors["PANEL"], padx=P(24), pady=P(20)); body.pack(fill="both", expand=True)
    app._lab(body, "다시 읽을 쪽", "H2" if "H2" in app.fonts else "BODY").pack(anchor="w")
    app._lab(body, (f"판독이 깨진 것으로 보이는 {len(found)}쪽을 찾아 넣었습니다. 더하거나 뺄 수 있습니다." if found else
                    "판독이 깨진 쪽을 자동으로 찾지 못했습니다. 글이 이상한 쪽 번호를 적으세요."), "BODY", "MUTED").pack(anchor="w", pady=(P(4), P(8)))
    chosen = sorted({*found, *([page] if page and not found else [])})
    value = tk.StringVar(window, spans(chosen))
    entry = ttk.Entry(body, textvariable=value, width=64); entry.pack(fill="x")
    app._lab(body, "예: 7, 62-63, 430-440   ·   PDF 쪽 번호입니다. HWPX의 쪽 번호와 다릅니다.", "CAP", "MUTED").pack(anchor="w", pady=(P(4), P(12)))
    app._lab(body, "구독 AI가 이 쪽만 원본 그림에서 정밀하게 다시 읽습니다. 한 쪽에 요청 3번쯤 듭니다.\n"
                   "직접 고친 쪽은 그대로 둡니다. 끝나면 「HWPX로 출력」을 눌러 문서를 새로 만드세요.", "BODY", justify="left").pack(anchor="w")
    row = tk.Frame(body, bg=app.colors["PANEL"]); row.pack(fill="x", pady=(P(16), 0))

    def run():
        from .pdfio import open_pdf
        if app.running or app.pdf() != pdf:
            return
        text = value.get().strip()
        try:
            with open_pdf(pdf) as doc:
                count = len(doc)
            if not text or not parse_pages(text, count):
                raise ValueError
        except Exception:
            messagebox.showerror(window.title(), "쪽 번호를 확인하세요. 예: 7, 62-63", parent=window)
            return
        app._env_optional_key = True
        if not app._prepare_env():
            return
        argv = command(app, text.replace(" ", ""))
        window.destroy()
        app.start(argv, "쪽 다시 읽기")
    app._btn(row, "다시 읽기", run, style="Accent.TButton", lock=False).pack(side="right")
    app._btn(row, "닫기", window.destroy, lock=False).pack(side="right", padx=(0, P(8)))
    window.bind("<Escape>", lambda _e: window.destroy())
    entry.bind("<Return>", lambda _e: run())
    entry.focus_set()
    window.entry, window.value, window.run = entry, value, run
    return window
