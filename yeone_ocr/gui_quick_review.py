"""Two windows over a finished book: quick correction of its doubtful places, and its printed forms."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import threading
import tkinter as tk
from tkinter import messagebox, ttk

STATES = {"": "남음", "kept": "그대로", "changed": "고침"}
WHY = {"mark": "AI가 확신하지 못했거나 로컬 엔진이 다르게 읽음", "term": "이 책의 다른 쪽과 표기가 다름"}


def _open(app, window):
    from .gui import APP_NAME
    from .gui_result_versions import ResultNavigation
    if app.running or getattr(app, "_closing", False):
        messagebox.showinfo(APP_NAME, "OCR 작업이 끝난 뒤 여십시오.", parent=app)
        return None
    if not app._need_pdf() or not app._result_editors_ready(app.pdf()):
        return None
    if Path(ResultNavigation.selected_result_work(app)) != Path(app.work()):
        messagebox.showinfo(APP_NAME, "다른 판독 결과를 보고 있습니다. 문서는 기본 작업으로 만들므로 여기서 고친 내용이 들어가지 않습니다. "
                                      "결과를 [기본 작업]으로 바꾼 뒤 여십시오.", parent=app)
        return None
    return window(app, app.pdf(), Path(app.work()))


def open_quick_review(app):
    return _open(app, QuickReviewWindow)


def open_glyph_forms(app):
    return _open(app, GlyphFormsWindow)


def _make_document(app, folder):
    """From the saved readings, as a local-first run makes its document: no model is called, no API key is asked for."""
    from .gui_document_actions import export_records
    export_records(app, folder=Path(folder), with_pdf=True)


class _BookWindow(tk.Toplevel):
    """Work on one background thread; answers come back on the window's own thread."""

    def __init__(self, app, pdf, work_dir, title, size):
        super().__init__(app)
        self.app, self.pdf, self.work_dir = app, pdf, work_dir
        self.stop = threading.Event()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="quick-review")
        self._closed = self.saving = False
        self.message = self.where = self.photo = None
        self.title(title)
        self.transient(app)
        self.geometry(f"{min(size[0], self.winfo_screenwidth() - 40)}x{min(size[1], self.winfo_screenheight() - 105)}")
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.grab_set()                                  # the same project must not change in another window meanwhile

    def ask(self, function, then, *args):
        future = self.executor.submit(function, *args)

        def poll():
            if self._closed:
                return
            if not future.done():
                self.after(40, poll)
                return
            error = future.exception()
            then(None if error else future.result(), error)
        self.after(20, poll)

    def fail(self, error):
        messagebox.showerror(self.title(), str(error) or type(error).__name__, parent=self)

    def close(self):
        if self._closed:
            return
        if self.saving:                                  # finish the save first, without blocking the window's thread
            self.after(40, self.close)
            return
        self._closed = True
        self.stop.set()
        self.executor.shutdown(wait=False, cancel_futures=True)
        self.grab_release()
        self.destroy()
        # Tk objects must die on this thread: left in reference cycles, a worker's garbage collection frees them.
        self.message = self.where = self.photo = None
        self.photos, self.rows, self.pictures = [], [], {}


class QuickReviewWindow(_BookWindow):
    def __init__(self, app, pdf, work_dir):
        super().__init__(app, pdf, work_dir, "빠른 교정", (980, 640))
        self.session, self.at, self.decided = None, 0, []
        self.pictures, self.asking, self._loading = {}, set(), None
        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)
        self.message = tk.StringVar(self, "확인할 곳을 모으고 있습니다…")
        ttk.Label(frame, textvariable=self.message).pack(anchor="w")
        bottom = ttk.Frame(frame)
        bottom.pack(side="bottom", fill="x", pady=(10, 0))
        self.b_back = ttk.Button(bottom, text="◀ 이전 (←)", command=lambda: self.move(-1))
        self.b_next = ttk.Button(bottom, text="건너뛰기 (→)", command=lambda: self.move(1))
        self.b_undo = ttk.Button(bottom, text="되돌리기 (Ctrl+Z)", command=self.undo)
        self.b_build = ttk.Button(bottom, text="고친 내용으로 문서 만들기…", command=self.build)
        for button in (self.b_back, self.b_next, self.b_undo):
            button.pack(side="left", padx=(0, 6))
        ttk.Button(bottom, text="닫기", command=self.close).pack(side="right")
        self.b_build.pack(side="right", padx=6)
        right = ttk.Frame(frame, width=340)
        right.pack(side="right", fill="y", padx=(14, 0), pady=(10, 0))
        right.pack_propagate(False)
        self.canvas = tk.Canvas(frame, background="#ffffff", highlightthickness=1, highlightbackground="#c9c4b8")
        self.canvas.pack(side="left", fill="both", expand=True, pady=(10, 0))
        self.canvas.bind("<Configure>", lambda _e: self.draw())
        self.where = tk.StringVar(self)
        ttk.Label(right, textvariable=self.where, wraplength=330).pack(anchor="w")
        self.line = tk.Text(right, height=4, wrap="char", font=("맑은 고딕", 15), relief="flat", padx=6, pady=6)
        self.line.tag_configure("here", foreground="#c01818", font=("맑은 고딕", 18, "bold"))
        self.line.configure(state="disabled", takefocus=0)
        self.line.pack(fill="x", pady=8)
        self.b_keep = ttk.Button(right, text="그대로 둠 (Enter)", command=self.keep)
        self.b_keep.pack(fill="x")
        self.choices = ttk.Frame(right)
        self.choices.pack(fill="x", pady=(6, 8))
        ttk.Label(right, text="직접 고치기 (F2) — 고치고 Enter").pack(anchor="w")
        self.entry = ttk.Entry(right, font=("맑은 고딕", 15))
        self.entry.pack(fill="x", pady=(2, 0))
        self.entry.bind("<Return>", self._typed)
        self.entry.bind("<Escape>", lambda _e: (self.show(), "break")[-1])
        self.bind("<Key>", self._key)
        self.bind("<Control-z>", lambda e: None if e.widget is self.entry else self.undo())   # typing is not a decision
        self._enable()
        from .quick_review import QuickReview
        self.ask(lambda: QuickReview(pdf, work_dir, should_stop=self.stop.is_set), self._ready)

    # ---------------------------------------------------------------- state
    def _ready(self, session, error):
        if error:
            self.fail(error)
            self.close()
            return
        self.session = session
        if not session.items:
            self.message.set("확인할 곳이 없습니다. 표시한 곳을 모두 확인했거나 처음부터 표시가 없는 책입니다.")
            self._enable()
            return
        self.show()

    @property
    def item(self):
        return self.session.items[self.at] if self.session and self.session.items else None

    def _enable(self):
        state = "normal" if self.item and not self.saving else "disabled"
        for button in (self.b_back, self.b_next, self.b_undo, self.b_keep, *self.choices.winfo_children()):
            button.configure(state=state)
        self.entry.configure(state=state)
        self.b_build.configure(state="normal" if self.session and self.session.items and not self.saving else "disabled")

    def show(self):
        item, items = self.item, self.session.items
        left = sum(not i["state"] for i in items)
        self.message.set(f"{self.at + 1} / {len(items)}곳 · 남음 {left} · 고침 {sum(i['state'] == 'changed' for i in items)}"
                         + (" · 모두 확인했습니다. [고친 내용으로 문서 만들기]를 누르세요." if not left else ""))
        self.where.set(f"PDF {item['page']}쪽 · {STATES[item['state']]}\n{item.get('note') or WHY[item['why']]}")
        before, after = self.session.context(item)
        self.line.configure(state="normal")
        self.line.delete("1.0", "end")
        self.line.insert("end", before)
        self.line.insert("end", self.session.value(item), "here")
        self.line.insert("end", after)
        self.line.configure(state="disabled")
        self._choices(item)
        self.entry.configure(state="normal")
        self.entry.delete(0, "end")
        self.entry.insert(0, self.session.value(item))
        self.focus_set()
        self._enable()
        self.draw()
        self._load(self.at)

    def _choices(self, item):
        for child in self.choices.winfo_children():
            child.destroy()
        for number, option in enumerate(item.get("choices") or (), 1):
            ttk.Button(self.choices, text=f"{number}.  {option}", command=lambda o=option: self.change(o)).pack(fill="x", pady=1)

    def _load(self, index):
        """The picture and the choices of this place, then of the next one."""
        items = self.session.items
        if index >= len(items) or index in self.asking or index in self.pictures:
            return
        if index != self.at and index != self.at + 1:
            return
        self.asking.add(index)
        item = items[index]

        def done(result, error):
            self.asking.discard(index)
            self.pictures[index] = error or result[0]
            item["choices"] = [] if error else result[1]
            for old in [k for k in self.pictures if abs(k - self.at) > 20]:
                del self.pictures[old]
            if index == self.at:                         # what is being typed stays, and so does the cursor
                self._choices(item)
                self._enable()
                self.draw()
            self._load(self.at)
            self._load(self.at + 1)
        self.ask(lambda: (self.session.picture(item, should_stop=self.stop.is_set), self.session.options(item)), done)

    def draw(self):
        self.canvas.delete("all")
        if not self.item:
            return
        found = self.pictures.get(self.at)
        wide, high = max(40, self.canvas.winfo_width()), max(40, self.canvas.winfo_height())
        if found is None or isinstance(found, Exception):
            self.canvas.create_text(wide // 2, high // 2, width=wide - 40, text="원본 그림을 준비하고 있습니다…" if found is None else
                                    f"원본 그림을 열 수 없습니다. {found}")
            return
        from PIL import ImageTk
        image, box = found
        scale = min((wide - 16) / image.width, (high - 16) / image.height, 4)
        size = max(1, round(image.width * scale)), max(1, round(image.height * scale))
        self.photo = ImageTk.PhotoImage(image.resize(size), master=self)
        x, y = (wide - size[0]) // 2, (high - size[1]) // 2
        self.canvas.create_image(x, y, anchor="nw", image=self.photo)
        if box:
            self.canvas.create_rectangle(x + box[0] * scale, y + box[1] * scale, x + box[2] * scale, y + box[3] * scale,
                                         outline="#c01818", width=2)
        else:
            self.canvas.create_text(wide // 2, high - 14, fill="#c01818", text="정확한 자리를 찾지 못해 쪽 전체를 보여 줍니다.")

    # ---------------------------------------------------------------- decisions
    def _decide(self, function, *args):
        if not self.item or self.saving:
            return "break"
        self.saving = True
        self._enable()

        def done(_result, error):
            self.saving = False
            if error:
                self.fail(error)
                self.show()
            elif self.item["state"]:
                self.decided = [i for i in self.decided if i is not self.item] + [self.item]
                self.next_open()
            else:
                self.show()
        self.ask(function, done, self.item, *args)
        return "break"

    def keep(self):
        return self._decide(self.session.keep)

    def change(self, value):
        return self._decide(self.session.change, value)

    def undo(self):
        """This place if it is decided, else the last decision made."""
        if not self.item or self.saving:
            return "break"
        self.decided = [i for i in self.decided if i["state"]]
        if not self.item["state"]:
            if not self.decided:
                return "break"
            self.at = next(k for k, i in enumerate(self.session.items) if i is self.decided[-1])
        self.decided = [i for i in self.decided if i is not self.item]
        return self._decide(self.session.undo)

    def next_open(self):
        items = self.session.items
        order = [*range(self.at + 1, len(items)), *range(self.at)]
        self.at = next((i for i in order if not items[i]["state"]), self.at)
        self.show()

    def move(self, step):
        if self.item and not self.saving:
            self.at = (self.at + step) % len(self.session.items)
            self.show()

    def _typed(self, _event):
        value = self.entry.get().strip()
        return self.keep() if value == self.session.value(self.item) and self.item["state"] != "changed" else self.change(value)

    def _key(self, event):
        if event.widget is self.entry or not self.item or self.saving:
            return None
        if event.keysym in ("Return", "KP_Enter"):
            if isinstance(event.widget, ttk.Button):
                event.widget.invoke()
                return "break"
            return self.keep()
        if event.keysym in ("Left", "Right"):
            self.move(-1 if event.keysym == "Left" else 1)
            return "break"
        if event.char.isdigit() and event.char != "0":
            choices = self.item.get("choices") or ()
            if int(event.char) <= len(choices):
                return self.change(choices[int(event.char) - 1])
        elif event.keysym == "F2":
            self.entry.focus_set()
            self.entry.icursor("end")
        elif event.keysym == "Escape":
            self.close()
        return None

    def build(self):
        app, folder = self.app, self.work_dir
        self.close()
        _make_document(app, folder)


class GlyphFormsWindow(_BookWindow):
    """Every character of the book that is printed in more than one way elsewhere: which one does this book use?"""
    KEEP, MIXED = "정하지 않음", "섞여 있음 (읽은 그대로)"

    def __init__(self, app, pdf, work_dir):
        super().__init__(app, pdf, work_dir, "이 책의 자형", (860, 640))
        self.rows, self.photos, self.session = [], [], None
        frame = ttk.Frame(self, padding=14)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, wraplength=800, text=(
            "같은 글자가 책마다 「淸」처럼도 「清」처럼도 인쇄됩니다. 원본 그림을 보고 이 책에 인쇄된 모양을 고르면 책 전체의 HWPX와 "
            "문자 PDF에 적용합니다. 저장된 판독은 바뀌지 않아 언제든 되돌릴 수 있습니다. "
            "「정하지 않음」은 「한국 표준 한자체」 설정을 따릅니다.")).pack(anchor="w")
        self.message = tk.StringVar(self, "책의 글자를 세고 있습니다…")
        ttk.Label(frame, textvariable=self.message).pack(anchor="w", pady=(8, 4))
        bottom = ttk.Frame(frame)
        bottom.pack(side="bottom", fill="x", pady=(10, 0))
        ttk.Button(bottom, text="취소", command=self.close).pack(side="right")
        self.b_save = ttk.Button(bottom, text="이 책에 저장", command=self.save, state="disabled")
        self.b_save.pack(side="right", padx=6)
        area = ttk.Frame(frame)
        area.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(area, highlightthickness=0, background=app.colors["PANEL"])
        scroll = ttk.Scrollbar(area, command=self.canvas.yview)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=scroll.set)
        self.body = ttk.Frame(self.canvas)
        self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.bind("<MouseWheel>", lambda e: self.canvas.yview_scroll(-1 if e.delta > 0 else 1, "units"))
        self.ask(self._survey, self._ready)

    def _survey(self):
        from .glyph_rules import load, survey
        from .quick_review import QuickReview
        session = QuickReview(self.pdf, self.work_dir, should_stop=self.stop.is_set)
        self.texts = {}
        for page, text in session.texts.items():         # the page as read: a mixed book's record is already standardised
            read = session.project.text(page)
            self.texts[page] = read if len(read) == len(text) else text
        return session, survey(self.texts.values()), load(self.work_dir)

    def _ready(self, result, error):
        if error:
            self.fail(error)
            self.close()
            return
        self.session, families, (change, mixed) = result
        self.saved, hidden = (change, mixed), max(0, len(families) - 60)
        families = families[:60]
        for family in families:
            self._row(family, change, mixed)
        self.message.set(f"{len(families)}가지 · 두 모양이 모두 나온 글자를 먼저 보여 줍니다."
                         + (f" 드문 글자 {hidden}가지는 줄였습니다." if hidden else "") if families else
                         "이 책에는 모양을 고를 글자가 없습니다.")
        self.b_save.configure(state="normal" if families else "disabled")
        self._pictures(0)

    def _row(self, family, change, mixed):
        forms = sorted(family["forms"], key=lambda c: (-family["forms"][c], c))
        frame = ttk.Frame(self.body, padding=(0, 6))
        frame.pack(fill="x")
        ttk.Label(frame, text="   ".join(f"{c} {family['forms'][c]:,}자" for c in forms), width=26,
                  font=("맑은 고딕", 13)).pack(side="left")
        value = tk.StringVar(self, self.KEEP)
        labels = {self.KEEP: None, **{f"모두 {c}": c for c in forms}, self.MIXED: None}
        chosen = next((c for c in forms if all(change.get(o) == c for o in forms if o != c)), None)
        if chosen:
            value.set(f"모두 {chosen}")
        elif any(pair <= set(forms) for pair in mixed):
            value.set(self.MIXED)
        ttk.Combobox(frame, textvariable=value, values=list(labels), state="readonly", width=20).pack(side="left", padx=8)
        shown = ttk.Label(frame, text="…")
        shown.pack(side="left")
        self.rows.append({"forms": forms, "value": value, "was": value.get(), "labels": labels, "shown": shown})

    def _samples(self, forms):
        """A few printed samples of the characters, side by side."""
        from PIL import Image
        cuts = []
        for form in forms:
            pages = [page for page, text in self.texts.items() if form in text]
            for page in pages[:5 if len(forms) == 1 else 3]:
                at = self.texts[page].find(form)
                if self.stop.is_set():
                    return None
                item = {"page": page, "start": at, "end": at + 1}
                image, box = self.session.picture(item, dpi=200, should_stop=self.stop.is_set)
                if box:
                    thick, middle = min(box[2] - box[0], box[3] - box[1]), ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
                    half = min(box[2] - box[0], 2.4 * thick) / 2, min(box[3] - box[1], 2.4 * thick) / 2
                    piece = image.crop((max(0, round(middle[0] - half[0])), max(0, round(middle[1] - half[1])),
                                        round(middle[0] + half[0]), round(middle[1] + half[1])))
                    scale = 64 / piece.height
                    cuts.append(piece.resize((max(1, round(piece.width * scale)), 64)))
        if not cuts:
            return None
        sheet = Image.new("RGB", (sum(c.width + 10 for c in cuts), 64), "white")
        x = 0
        for cut in cuts:
            sheet.paste(cut, (x, 0))
            x += cut.width + 10
        return sheet

    def _pictures(self, index):
        if index >= len(self.rows):
            return
        row = self.rows[index]

        def done(sheet, error):
            if sheet is None:
                row["shown"].configure(text="그림 없음" if not error else "그림을 열 수 없음")
            else:
                from PIL import ImageTk
                photo = ImageTk.PhotoImage(sheet, master=self)
                self.photos.append(photo)
                row["shown"].configure(image=photo, text="")
            self._pictures(index + 1)
        self.ask(self._samples, done, row["forms"])

    def save(self):
        from .glyph_rules import save
        change, mixed = dict(self.saved[0]), set(self.saved[1])
        for row in self.rows:
            if row["value"].get() == row["was"]:
                continue                                        # untouched: a rule this list cannot show stays
            forms = row["forms"]
            for form in forms:
                change.pop(form, None)
            mixed = {pair for pair in mixed if not pair <= set(forms)}
            target = row["labels"].get(row["value"].get())
            if target:
                change.update({c: target for c in forms if c != target})
            elif row["value"].get() == self.MIXED:
                mixed.update(frozenset((forms[0], c)) for c in forms[1:])
        try:
            save(self.work_dir, change, mixed)
        except (OSError, ValueError) as exc:
            self.fail(exc)
            return
        app, folder = self.app, self.work_dir
        self.close()
        if messagebox.askyesno("이 책의 자형", "저장했습니다. 지금 문서를 다시 만들까요?", parent=app):
            _make_document(app, folder)
