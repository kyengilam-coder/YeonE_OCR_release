"""Documents made again from a finished reading: what will come out is told before it starts, for one book or for many."""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .book_queue import BookQueue
from .state import INTERNAL_DIR, public_root, work_dir_in

FORMATS = {"both": "HWPX + 문자 PDF", "hwpx": "HWPX", "pdf": "문자 PDF"}


@dataclass(frozen=True)
class Choice:
    format: str = "hwpx"
    fresh: bool = False              # the usual typesetting this once, whatever template or rule the book has
    ai: bool = True                  # the AI of the settings divides the text, where the settings allow it
    whole: bool = False              # every page read, whatever page range is filled in
    bookmarks: str = "auto"          # of the PDF (pdf_outline.POLICIES)


def look(pdf, folder, pages=""):
    """What a saved reading holds, from its files alone. Slow for a long book: not on the window's thread."""
    from .garbled import garbled_pages, spans
    from .pdfio import open_pdf, parse_pages
    from .state import Work
    from .old_readings import at_home
    folder = Path(folder)
    out = {"read": 0, "total": 0, "version": "", "same": True, "garbled": [], "inside": 0, "error": "", "saved_ai": 0, "bad_range": False, "lost": 0}
    if not (folder / "source.json").is_file() or not any((folder / "readings").glob("p*.json")):
        return {**out, "error": "이 폴더에는 판독 기록이 없습니다. 먼저 OCR을 하거나 다른 폴더를 고르세요."}
    work = Work(pdf, folder, initialize=False)
    records = [r for r in work.records(repair=False) if r.get("merged")]
    versions = sorted({str(r.get("version") or "") for r in records} - {""}, key=lambda v: [int(x) if x.isdigit() else 0 for x in v.split(".")])
    out["read"], out["version"] = len(records), versions[0] if versions else ""
    out["same"] = work.source_matches()
    with open_pdf(pdf) as doc:
        out["total"] = len(doc)
        if pages:
            try:
                chosen = set(parse_pages(pages, len(doc)))
                out["inside"] = sum(r["pdf_page"] in chosen for r in records)
            except (ValueError, SystemExit):
                out["bad_range"] = True
    project = lambda r: (at_home(r, folder).get("local_first") or {}).get("project_path")
    out["lost"] = sum(1 for r in records if (path := project(r)) and not Path(path).exists())
    out["garbled"] = garbled_pages(records)
    out["spans"] = spans(out["garbled"])
    from .old_way import is_old_way, waiting
    out["old_way"] = len({r["pdf_page"] for r in records if is_old_way(r)} | set(waiting(folder)))
    out["saved_ai"] = sum(1 for _ in (folder / "ai-editor").glob("*.json")) if (folder / "ai-editor").is_dir() else 0
    return out


def plain_reason(app):
    """Why the usual new typesetting would not be used under the settings of this book, or ""."""
    from .gui_hwpx_layout import enabled, restriction
    if enabled(app):
        return ""
    why = {"책별 양식·규칙": "이 책에 고른 양식이나 짜임 규칙 때문에", "원문 유지": "「원문 그대로 유지」 설정 때문에",
           "원본 서식 꺼짐": "원본 서식 설정이 꺼져 있어"}.get(restriction(app))
    return why or ("문서 짜임이 기본 편집이 아니어서" if app.layout_key() not in ("flow", "auto") else "편집 정교화가 꺼져 있어")


def options(app, choice):
    """The options of `build` for this choice."""
    from .gui_hwpx_layout import Publication, editor_choice
    made = list(app._build_opts())
    if choice.fresh:
        out, skip = [], 0
        for k, opt in enumerate(made):
            if skip:
                skip -= 1
            elif opt in ("--layout", "--template", "--preset"):
                skip = 1
            elif opt not in ("--hwpx-original-text", "--hwpx-no-source-typography", "--source-review"):
                out.append(opt)
        made = ["--layout", "flow", *out]
        Publication.read(app).apply(made)
        if "--hwpx-editor-ai" not in made and (editor := editor_choice(app)) != "off":
            made += ["--hwpx-editor-ai", editor]
    if not choice.ai and "--hwpx-editor-ai" in made:
        at = made.index("--hwpx-editor-ai")
        del made[at:at + 2]
    made = [opt for opt in made if opt != "--textlayer-pdf"]
    if choice.format == "both":
        made += ["--textlayer-pdf", "--bookmarks", choice.bookmarks]
    if "--no-context-model" not in made:
        made.append("--no-context-model")
    return made


def make(app, folder, choice):
    """Start the documents of the open book. False when something stands in the way (the user was told)."""
    from .gui import App, template_ok, preset_ok
    from .gui_hwpx_layout import outline_options
    from .output_names import next_document_path
    if app.running or not app._need_pdf() or not App._result_editors_ready(app, app.pdf()):
        return False
    folder, out_dir = Path(folder), public_root(Path(folder)) / "out"
    pages = [] if choice.whole else app._pages()
    if choice.format == "pdf":
        out = next_document_path(out_dir, app.pdf(), ".pdf")
        app.start(["textlayer", app.pdf(), "--work", str(folder), "--out", str(out), "--bookmarks", choice.bookmarks] + pages
                  + outline_options(app, choice.ai and choice.bookmarks != "original"),
                  "기존 OCR로 문자 PDF 만들기", open_after=out)
        return True
    if not App._corrections_ok(app):
        return False
    app._env_need_key = False
    if not app._prepare_env() or not choice.fresh and not (template_ok(app) and preset_ok(app)):
        return False
    app.start(["build", app.pdf(), "--work", str(folder), "--reuse-records"] + pages + options(app, choice),
              f"기존 OCR로 {FORMATS[choice.format]} 만들기", open_after=out_dir)
    return True


class ReissueDialog(tk.Toplevel):
    def __init__(self, app, format="hwpx"):
        from .gui_hwpx_layout import editor_blocked, editor_choice
        from .pdf_outline import POLICIES
        super().__init__(app, bg=app.colors["PANEL"])
        self.app, self.source, self.found, self._asked = app, app.pdf(), None, 0
        P = app.px
        self.title("읽은 책을 다시 출력"); self.transient(app)
        body = self.body = tk.Frame(self, bg=app.colors["PANEL"], padx=P(24), pady=P(18)); body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        text = lambda words, colour="INK", **k: app._lab(body, words, "BODY", colour, justify="left", anchor="w", wraplength=P(560), **k)
        row = iter(range(40))
        put = lambda w, top=0, **k: w.grid(row=next(row), column=0, sticky=k.pop("sticky", "w"), pady=(P(top), 0), **k)
        self.folder, self.current = tk.StringVar(self), app.selected_result_work()
        put(app._lab(body, "사용할 판독 기록", "BODY_B"))
        place = tk.Frame(body, bg=app.colors["PANEL"]); put(place, 6, sticky="ew"); place.columnconfigure(0, weight=1)
        ttk.Entry(place, textvariable=self.folder, width=60, state="readonly").grid(row=0, column=0, sticky="ew")
        app._btn(place, "찾아보기…", self._browse, lock=False).grid(row=0, column=1, padx=(P(8), 0))
        if app.work() != self.current:
            app._btn(place, "기본 작업", lambda: self.use(app.work()), style="Link.TButton", lock=False).grid(row=0, column=2, padx=(P(8), 0))
        self.state = text("판독 기록을 확인하고 있습니다…", "MUTED"); put(self.state, 6, sticky="ew")
        self.broken = tk.Frame(body, bg=app.colors["PANEL"]); put(self.broken, sticky="ew")
        self.l_broken = app._lab(self.broken, "", "BODY", "WARN", justify="left", wraplength=P(430)); self.l_broken.pack(side="left")
        app._btn(self.broken, "다시 읽기…", self._reread, style="Link.TButton", lock=False).pack(side="right")
        self.broken.grid_remove()
        self.old_way = tk.Frame(body, bg=app.colors["PANEL"]); put(self.old_way, 4, sticky="ew")
        self.l_old_way = app._lab(self.old_way, "", "BODY", "WARN", justify="left", wraplength=P(400)); self.l_old_way.pack(side="left")
        self.b_old_way = app._btn(self.old_way, "새 방식으로 다시 읽기…", self._read_anew, style="Link.TButton", lock=False)
        self.old_way.grid_remove()

        put(app._lab(body, "만들 문서", "BODY_B"), 14)
        self.format = tk.StringVar(self, format)
        formats = tk.Frame(body, bg=app.colors["PANEL"]); put(formats, 6)
        for key, name in FORMATS.items():
            ttk.Radiobutton(formats, text=name, variable=self.format, value=key, command=self.refresh).pack(side="left", padx=(0, P(16)))

        pages = app.v_pages.get().strip() if vars(app).get("v_pages") is not None else ""
        self.pages, self.whole = pages, tk.BooleanVar(self, False)
        if pages:
            put(text(f"쪽 범위가 {pages}쪽으로 정해져 있어 그 쪽만 나옵니다."), 10, sticky="ew")
            put(ttk.Checkbutton(body, text="이번에는 읽은 쪽을 모두 출력", variable=self.whole, command=self.refresh), 2)
        self.reason = plain_reason(app)
        self.fresh = tk.BooleanVar(self, False)
        self.l_look = text(f"{self.reason} 새 책 편집(표지·차례·문단·표·책갈피 정리)이 적용되지 않습니다." if self.reason else "새 책 편집을 적용합니다."); put(self.l_look, 10, sticky="ew")
        self.c_fresh = ttk.Checkbutton(body, text="이번에는 새 책 편집으로 만들기 (책 설정은 바뀌지 않음)", variable=self.fresh, command=self.refresh); put(self.c_fresh, 2)
        self.editor, blocked = editor_choice(app), editor_blocked(app)
        self.ai = tk.BooleanVar(self, True)
        self.l_ai = text(""); put(self.l_ai, 10, sticky="ew")
        self._why_off = blocked or "설정에서 꺼져 있음"
        self.c_ai = ttk.Checkbutton(body, text="AI가 문단·제목·원문을 나눠 편집", variable=self.ai, command=self.refresh); put(self.c_ai, 2)
        marks = self.marks = tk.Frame(body, bg=app.colors["PANEL"]); put(marks, 10, sticky="w")
        app._lab(marks, "문자 PDF 책갈피", "BODY").pack(side="left")
        self._policies = POLICIES
        kept = vars(app).get("cfg", {}).get("pdf_bookmarks", "auto")
        self.bookmarks = tk.StringVar(self, POLICIES.get(kept, POLICIES["auto"]))
        ttk.Combobox(marks, textvariable=self.bookmarks, values=list(POLICIES.values()), state="readonly", width=36).pack(side="left", padx=(P(8), 0))
        self.bookmarks.trace_add("write", lambda *_: self.refresh())
        self.where = text("", "MUTED"); put(self.where, 12, sticky="ew")
        buttons = tk.Frame(body, bg=app.colors["PANEL"]); put(buttons, 16, sticky="ew")
        app._btn(buttons, "여러 책 한꺼번에…", self._many, style="Link.TButton", lock=False).pack(side="left")
        self.b_make = app._btn(buttons, "만들기", self.submit, style="Accent.TButton", lock=False); self.b_make.pack(side="right")
        app._btn(buttons, "취소", self.destroy, lock=False).pack(side="right", padx=(0, P(8)))
        self.bind("<Escape>", lambda _e: self.destroy())
        self.use(self.current)

    def use(self, folder):
        self.folder.set(str(folder)); self.found = None; self._asked += 1
        self.where.configure(text=f"저장 위치  {public_root(Path(folder)) / 'out'}")
        self.refresh()
        done, asked, source, pages = [], self._asked, self.source, self.pages      # the thread must not hold the window

        def work():
            try:
                done.append(look(source, folder, pages))
            except Exception as exc:                         # noqa: BLE001 - told in the window
                done.append({"error": f"판독 기록을 확인하지 못했습니다. {exc}"})
        threading.Thread(target=work, daemon=True).start()

        def wait():
            if not self.winfo_exists() or asked != self._asked:
                return
            if done:
                self.found = done[0]; self.refresh()
            else:
                self.after(80, wait)
        wait()

    def _browse(self):
        chosen = filedialog.askdirectory(parent=self, title="판독 기록이 있는 결과 폴더 또는 작업자료 선택", initialdir=str(Path(self.source).parent))
        if chosen:
            path = Path(chosen)
            self.use(path if path.name == INTERNAL_DIR else work_dir_in(path))

    def _reread(self):
        page = self.found and self.found.get("garbled")
        self.destroy()
        from .gui_reread import open_dialog
        open_dialog(self.app, page[0] if page else None)

    def _read_anew(self):
        """The usual start of a reading: it asks once more, with the number of requests."""
        from .gui import App, OCR_STRATEGY_LABELS
        if App._ocr_strategy(self.app) not in ("local-first", "local-plans"):
            messagebox.showinfo("새 방식으로 다시 읽기", f"「읽는 방법」을 「{OCR_STRATEGY_LABELS['local-first']}」로 바꾼 뒤 다시 누르세요.", parent=self)
            return
        self.destroy()
        self.app.do_run()

    def choice(self):
        policy = next((k for k, name in self._policies.items() if name == self.bookmarks.get()), "auto")
        return Choice(self.format.get(), bool(self.reason and self.fresh.get()), self.ai.get(), self.whole.get(), policy)

    def _show(self, widget, shown):
        (widget.grid if shown else widget.grid_remove)()

    def refresh(self):
        found, hwpx = self.found, self.format.get() != "pdf"
        new = hwpx and (not self.reason or self.fresh.get())
        self._show(self.l_look, hwpx); self._show(self.c_fresh, hwpx and bool(self.reason))
        outline = not hwpx and self.choice().bookmarks != "original"           # a PDF alone: only its bookmarks are for the AI
        self._show(self.l_ai, new or outline); self._show(self.c_ai, (new or outline) and self.editor != "off")
        self.c_ai.configure(text="AI가 책 전체를 보고 책갈피를 정리" if outline else "AI가 문단·제목·원문·책갈피를 나눠 편집")
        self._show(self.marks, self.format.get() != "hwpx")
        if outline:
            self.l_ai.configure(text=f"AI 책갈피 정리는 쓰지 않습니다({self._why_off}). PC에서만 정리합니다." if self.editor == "off" else
                                "AI 책갈피 정리 · 책의 제목과 목차가 구독 AI로 전송됩니다. 본문은 보내지 않습니다." if self.ai.get() else "이번에는 AI 없이 PC에서만 책갈피를 정리합니다.")
        elif self.editor == "off":
            self.l_ai.configure(text=f"AI 편집은 쓰지 않습니다({self._why_off}). PC에서만 편집하며 사용량이 들지 않습니다.")
        else:
            saved = found and found.get("saved_ai")
            self.l_ai.configure(text="AI 편집 · 읽은 글이 구독 AI로 전송됩니다. " + ("전에 받은 답이 있어 달라진 부분만 새로 요청합니다." if saved else
                                                                  "이 책은 처음이라 구독 사용량이 듭니다.") if self.ai.get() else "이번에는 AI 없이 PC에서만 편집합니다.")
        self._show(self.broken, bool(found and found.get("garbled")))
        ready = bool(found and not found.get("error") and found.get("same"))
        self._show(self.old_way, bool(ready and found.get("old_way")))
        if ready and found.get("old_way"):
            here = Path(self.folder.get()) == Path(self.app.work())
            self.l_old_way.configure(text=f"{found['old_way']:,}쪽은 예전 방식으로 읽은 기록이라 줄의 위치가 없습니다. 그대로 출력할 수 있지만, 새 방식으로 다시 읽으면 편집이 더 정확합니다.")
            (self.b_old_way.pack if here else self.b_old_way.pack_forget)(**({"side": "right"} if here else {}))
        if found is None:
            self.state.configure(text="판독 기록을 확인하고 있습니다…")
        elif found.get("error"):
            self.state.configure(text=found["error"])
        elif not found["same"]:
            self.state.configure(text="지금 고른 PDF가 읽을 때의 파일과 다릅니다. 책갈피만 고쳐 저장해도 다른 파일이 됩니다. 읽을 때 쓴 원본 PDF를 다시 고르세요.")
        else:
            words = f"PDF {found['total']:,}쪽 가운데 {found['read']:,}쪽을 읽은 기록" + (f" · {found['version']}판에서 읽음" if found["version"] else "")
            if found["read"] < found["total"]:
                words += f"\n읽지 않은 {found['total'] - found['read']:,}쪽은 문서에 들어가지 않습니다."
            if self.pages and not self.whole.get():
                words += "\n쪽 범위를 읽을 수 없습니다. 고치거나 아래에서 모두 출력을 고르세요." if found["bad_range"] else f"\n이번에 나올 쪽: {found['inside']:,}쪽"
                ready = ready and found["inside"] > 0
            if found["lost"]:
                words += f"\n{found['lost']:,}쪽은 교정 기록(comparison 폴더)이 없어 직접 고친 글이 있었다면 들어가지 않습니다. 결과 폴더 전체를 옮겼는지 확인하세요."
            self.state.configure(text=words)
            if found["garbled"]:
                self.l_broken.configure(text=f"글이 깨진 것으로 보이는 {len(found['garbled'])}쪽({found['spans'][:80]})은 다시 출력해도 고쳐지지 않습니다. 먼저 다시 읽으세요.")
        self.b_make.configure(state="normal" if ready else "disabled")

    def submit(self):
        choice, folder = self.choice(), Path(self.folder.get())
        if str(self.b_make.cget("state")) == "disabled":
            return
        if self.app.running or vars(self.app).get("_planning") or self.app.pdf() != self.source:
            messagebox.showinfo("다시 출력", "그 사이 다른 작업이 시작되었거나 책이 바뀌었습니다. 끝난 뒤 다시 여세요.", parent=self)
            return
        self._remember(choice)
        self.destroy()
        make(self.app, folder, choice)

    def _remember(self, choice):
        cfg = vars(self.app).get("cfg")
        if isinstance(cfg, dict) and cfg.get("pdf_bookmarks", "auto") != choice.bookmarks:
            cfg["pdf_bookmarks"] = choice.bookmarks
            from .gui import write_config
            try:
                write_config(self.app)
            except OSError:
                pass

    def _many(self):
        choice = self.choice()
        paths = filedialog.askopenfilenames(parent=self, title="다시 출력할 책의 원본 PDF 고르기 (여러 권 선택 가능)", filetypes=[("PDF", "*.pdf")]) or ()
        if not paths:
            return
        ai = "AI 편집이나 책갈피 정리를 쓰는 책은 구독 사용량이 듭니다.\n" if (choice.format != "pdf" or choice.bookmarks != "original") and self.editor != "off" and choice.ai else ""
        words = (f"고른 {len(paths)}권을 {FORMATS[choice.format]}로 차례로 다시 만듭니다.\n\n"
                 f"책마다 읽은 쪽을 모두 출력합니다. 판독 기록이 없는 책은 건너뜁니다. 책을 다시 읽지는 않습니다.\n{ai}")
        if choice.format == "pdf":
            if not messagebox.askokcancel("여러 책 다시 출력", words, parent=self):
                return
        else:
            fresh = messagebox.askyesnocancel("여러 책 다시 출력", words + "\n모든 책을 새 책 편집으로 만들까요?\n[예] 새 책 편집으로 통일 (권장)\n[아니요] 책마다 저장된 설정대로", parent=self)
            if fresh is None:
                return
            choice = replace(choice, fresh=fresh)
        self._remember(choice)
        self.destroy()
        start_many(self.app, paths, choice)


def open_dialog(app, format="hwpx", many=False):
    if app.running or not app._need_pdf():
        return None
    window = ReissueDialog(app, format)
    window.grab_set()
    if many:
        window.after(200, lambda: window.winfo_exists() and window._many())
    return window


# ---- many books -----------------------------------------------------------------------------------------------------------

def start_many(app, paths, choice):
    """Make the documents of these books again, one after another. The list is not kept when the window closes."""
    books = BookQueue()
    books.add(paths)
    books.active = True
    from .gui import App
    values = app._book_values()                              # for books that have none of their own, not those of the book before
    books.settings = {k: values[k] for k in ("layout", "template", "preset", "bold_split", "mode") if k in values}
    books.first_kept = App._has_book_settings(app)
    app._reissue = books, replace(choice, whole=True), app.pdf()
    _next(app)


def _next(app):
    from .gui import App
    held = vars(app).get("_reissue")
    if not held or vars(app).get("_closing"):
        return
    books, choice, first = held
    if app.running or vars(app).get("_planning") or vars(app).get("_update_installing"):            # something else was started meanwhile
        _done(app, "다른 작업을 시작해 멈춤")
        return
    path = books.next()
    if path is None or App._disk_full(app, path):
        _done(app, "" if path is None else "디스크 여유가 1GB보다 적어 멈춤")
        return
    books.take(path)
    app._append(f"다시 출력합니다: {Path(path).name} · 남은 책 {len(books.waiting)}권\n")
    why, before, folder = "", set(app.winfo_children()), None
    from .book_queue import NeedsAnswer
    try:
        with App._nobody_there(app):
            app.select_tab(0)
            app._use_pdf(path)
            if not App._has_book_settings(app):
                app._apply_book(dict(books.settings))
            folder = Path(app.selected_result_work())
            if not (folder / "source.json").is_file():
                folder = app.work()
            if not (folder / "source.json").is_file() or not any((folder / "readings").glob("p*.json")):
                why = "판독 기록이 없어 건너뜀"
            elif not make(app, folder, replace(choice, fresh=choice.fresh and bool(plain_reason(app)))):
                why = "시작하지 못함 · 이 책의 설정을 확인하세요"
    except NeedsAnswer as exc:
        why = "시작하지 못함 · " + " ".join(str(exc).split())[:120]
        for window in set(app.winfo_children()) - before:
            if isinstance(window, tk.Toplevel):
                window.destroy()
    except Exception as exc:                                 # noqa: BLE001 - one book must not end the rest
        why = f"시작하지 못함 · {type(exc).__name__}: {str(exc)[:120]}"
    if not app.running:
        books.note(path, why or "시작하지 못함")
        app.after(50, lambda: _next(app))


def finished(app, kind, words):
    """A run ended. True when it was one of these books: the next one starts, and no window waits for an answer."""
    held = vars(app).get("_reissue")
    if not held:
        return False
    books = held[0]
    books.note(app.pdf(), words)
    if kind == "stopped":
        _done(app, "멈춤")
    else:
        app.after(1200, lambda: _next(app))
    return True


def _done(app, stopped):
    from .gui import APP_NAME
    books, _choice, first = vars(app).pop("_reissue")
    left = [f"· {Path(p).name}: 만들지 않음" for p in books.waiting]
    summary = "\n".join([f"· {Path(path).name}: {words}" for path, words in books.finished] + left)
    head = f"여러 책 다시 출력을 {'멈췄습니다 · ' + stopped if stopped else '마쳤습니다'}."
    app._append(f"{head}\n{summary}\n")
    if first and first != app.pdf() and Path(first).is_file() and not app.running:
        app._use_pdf(first)
        if not books.first_kept:
            app._apply_book(dict(books.settings))
    from .power import call_attention
    call_attention(app)
    shown = summary.splitlines()
    messagebox.showinfo(APP_NAME, head + "\n\n" + "\n".join(shown[:20]) + (f"\n… 외 {len(shown) - 20}권(실행 기록에 모두 있음)" if len(shown) > 20 else ""))
    queue = vars(app).get("_books")                          # books to read, asked for while these were made
    if queue is not None and queue.waiting and not queue.paused and not queue.active and not app.running and not stopped:
        app.resume_queue()
