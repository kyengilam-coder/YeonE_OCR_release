"""쪽 보기: 원본 쪽과 읽은 글을 나란히 보여 준다. 읽는 동안에는 방금 끝난 쪽을 따라간다.

파일을 읽고 그림을 줄이는 일은 뒤 스레드 하나가 맡고, 늦게 온 결과는 버린다."""
from pathlib import Path
import io
import threading
import tkinter as tk
from tkinter import ttk

from . import gui_workspace as workspace

EMPTY = "아직 읽지 않은 쪽입니다."
BLANK = "글이 없는 쪽입니다."


def record_text(record) -> str:
    """The page as it goes into the document: a line per printed line, a blank line between regions."""
    merged = (record or {}).get("merged") or {}
    parts = []
    for region in merged.get("regions") or []:
        lines = [column.get("text") or "" for paragraph in region.get("paragraphs") or []
                 for column in paragraph.get("columns") or []]
        text = "\n".join(line for line in lines if line.strip())
        if text:
            parts.append(text)
    return "\n".join(parts)


def trimmed(picture):
    """The page without its empty margins, so that the print is as large as the pane allows."""
    from PIL import Image
    small = picture.convert("L").reduce(max(1, picture.width // 400))
    lo, hi = small.getextrema()
    if hi - lo < 40:
        return picture
    box = small.point([255 if v < (lo + 2 * hi) / 3 else 0 for v in range(256)]).getbbox()
    if not box:
        return picture
    x, y = picture.width / small.width, picture.height / small.height
    pad = picture.width * .025
    box = (max(0, int(box[0] * x - pad)), max(0, int(box[1] * y - pad)),
           min(picture.width, int(box[2] * x + pad)), min(picture.height, int(box[3] * y + pad)))
    return picture.crop(box) if box[2] - box[0] > 20 and box[3] - box[1] > 20 else picture


def fitted(picture, size, wide):
    """The trimmed page in the pane: all of it, or as wide as the pane (then it scrolls)."""
    from PIL import Image
    picture = trimmed(picture)
    scale = size[0] / picture.width if wide else min(size[0] / picture.width, size[1] / picture.height)
    scale = min(scale, 2.0)
    return picture.resize((max(1, round(picture.width * scale)), max(1, round(picture.height * scale))), Image.Resampling.LANCZOS)


def load_page(pdf, work_dir, number, size, wide=False):
    """(picture or None, text) of one page; never raises for a page that is not there yet."""
    import json
    from PIL import Image
    work_dir = Path(work_dir)
    text = EMPTY
    try:
        record = json.loads((work_dir / "readings" / f"p{number:03d}.json").read_text(encoding="utf-8"))
        text = record_text(record) or BLANK
    except (OSError, ValueError):
        pass
    try:
        data = (work_dir / "pages" / f"p{number:03d}.png").read_bytes()     # not held open: the run may be replacing it
        with Image.open(io.BytesIO(data)) as source:
            picture = source.convert("RGB")
        return fitted(picture, size, wide), text
    except (OSError, ValueError):
        pass
    try:                                                 # not rendered yet: from the PDF itself
        from ab_ocr import ocr
        from . import cli
        from .gui_preview import preview_image
        with ocr._RENDER_LOCK, cli.DOC_LOCK:              # PyMuPDF belongs to one thread at a time
            picture = preview_image(str(pdf), (1600, 2200), number - 1)
        return fitted(picture, size, wide), text
    except Exception:
        return None, text


class PageView:
    def __init__(self, app, parent):
        self.app = app
        C, P = app.colors, app.px
        self.card = ttk.Frame(parent, style="Card.TFrame", padding=(P(20), P(12), P(20), P(14)))
        body = tk.Frame(self.card, bg=C["PANEL"]); body.pack(fill="both", expand=True)
        head = tk.Frame(body, bg=C["PANEL"]); head.pack(fill="x")
        workspace.heading(app, head, "docs", "쪽 보기")
        self.follow = tk.BooleanVar(app, True)
        self.check = ttk.Checkbutton(head, text="읽는 쪽 따라가기", variable=self.follow, command=self._followed)
        self.check.pack(side="right")
        self.forward = app._btn(head, "다음 쪽 ▶", lambda: self.step(1), style="Tool.TButton", lock=False, tip="Page Down")
        self.forward.pack(side="right", padx=(P(4), P(16)))
        self.total = app._lab(head, "", "BODY", "MUTED"); self.total.pack(side="right", padx=(P(4), P(8)))
        self.number = tk.StringVar(app)
        self.entry = ttk.Entry(head, textvariable=self.number, width=5, justify="center")
        self.entry.pack(side="right")
        self.entry.bind("<Return>", self._typed)
        self.back = app._btn(head, "◀ 이전 쪽", lambda: self.step(-1), style="Tool.TButton", lock=False, tip="Page Up")
        self.back.pack(side="right", padx=(0, P(8)))
        self.fit = app._btn(head, "한 쪽 전체", self._zoom, style="Tool.TButton", lock=False,
                            tip="원본을 칸 너비에 맞춰 크게 보거나 한 쪽 전체를 봅니다. 그림을 눌러도 바뀝니다.")
        self.fit.pack(side="right", padx=(0, P(16)))
        from .gui_reread import open_dialog
        self.again = app._btn(head, "다시 읽기…", lambda: open_dialog(app, self.page), style="Tool.TButton",
                              tip="글이 이상한 쪽을 골라 구독 AI가 원본 그림에서 다시 읽게 합니다. 판독이 깨진 쪽은 자동으로 찾아 줍니다.")
        self.again.pack(side="right", padx=(0, P(8)))
        self.note = app._lab(head, "", "CAP", "WARN"); self.note.pack(side="right", padx=(0, P(12)))
        panes = tk.Frame(body, bg=C["PANEL"]); panes.pack(fill="both", expand=True, pady=(P(10), 0))
        panes.columnconfigure((0, 1), weight=1, uniform="page"); panes.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(panes, bg=C["QUIET"], highlightthickness=0, bd=0, width=P(80), height=P(200))
        self.canvas.grid(row=0, column=0, sticky="nsew", padx=(0, P(6)))
        self.canvas.configure(cursor="hand2")
        self.wide = True                                 # large enough to read; the wheel moves it
        self._shown = None
        self.canvas.bind("<Button-1>", self._zoom)
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            self.canvas.bind(event, self._wheel)
        from .gui import Tip
        Tip(self.canvas, "누르면 한 쪽 전체 · 다시 누르면 크게", app)
        right = tk.Frame(panes, bg=C["FIELD"], highlightthickness=1, highlightbackground=C["LINE"])
        right.grid(row=0, column=1, sticky="nsew", padx=(P(6), 0))
        family = app.fonts["BODY"][0]
        self.text = tk.Text(right, wrap="word", width=10, height=4, font=(family, 13), bg=C["FIELD"], fg=C["INK"],
                            relief="flat", bd=0, highlightthickness=0, padx=P(16), pady=P(12), spacing1=P(3), spacing3=P(3),
                            selectbackground=C["SEL"], selectforeground=C["INK"], state="disabled", cursor="arrow")
        bar = ttk.Scrollbar(right, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y"); self.text.pack(side="left", fill="both", expand=True)
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>", "<Button-1>"):
            self.text.bind(event, self._stay, add="+")
        self.text.tag_configure("quiet", foreground=C["MUTED"], font=app.fonts["BODY"])
        self.canvas.bind("<Configure>", self._resized, add="+")
        self.page, self.book, self.pages = None, None, 0
        self._photo, self._job, self._done, self._busy, self._asked = None, None, [], False, None
        self._follow_job = None

    # ---- what to show
    def sync(self):
        """Called when the source, the counts or the run changed."""
        pdf = self.app.pdf()
        book = (pdf, str(self.app.work())) if pdf else None
        pages = len(vars(self.app).get("_strip_pages") or ())
        if book != self.book:
            self.book, self.page = book, None
        strip = vars(self.app).get("_strip_pages") or []
        self.pages = pages
        self.total.configure(text=f"/ {strip[-1]:,}" if strip else "")
        if book and self.page is None and strip:
            self.show(strip[0])
        (self.check.pack if self.app.running else self.check.pack_forget)(**({"side": "right"} if self.app.running else {}))

    def finished(self, number):
        """A page of the running job was recorded."""
        if self.app.running and (self.follow.get() or number == self.page):      # the page on view is read again even when it stays
            self.page = number
            if self._follow_job is None:                  # many pages may finish at once: the last one is enough
                self._follow_job = self.card.after(250, self._catch_up)

    def _catch_up(self):
        self._follow_job = None
        if self.page is not None:
            self.show(self.page)

    def _followed(self):
        live = [n for n, mark in (vars(self.app).get("_page_live") or {}).items() if mark in ("done", "review_pending", "engine_issue", "engine_and_review")]
        if self.follow.get() and live:
            self.show(live[-1])

    def step(self, by):
        strip = vars(self.app).get("_strip_pages") or []
        if not strip or self.page is None:
            return
        import bisect
        at = bisect.bisect_left(strip, self.page) + by
        self.follow.set(False)
        self.show(strip[max(0, min(len(strip) - 1, at))])

    def _typed(self, _event=None):
        strip = vars(self.app).get("_strip_pages") or []
        try:
            wanted = int(self.number.get())
        except ValueError:
            wanted = None
        if wanted in strip:
            self.follow.set(False)
            self.show(wanted)
        elif self.page is not None:
            self.number.set(str(self.page))
            if strip:
                self.note.configure(text=f"{strip[0]}~{strip[-1]} 사이에서 고르세요")
                self.card.after(3000, lambda: self.note.configure(text=""))

    def pick(self, number):
        """A cell of the page strip was pressed."""
        self.follow.set(False)
        self.show(number)

    def _zoom(self, _event=None):
        self.wide = not self.wide
        self.fit.configure(text="한 쪽 전체" if self.wide else "크게 보기")
        self._stay()
        if self.page is not None:
            self.show(self.page)

    def _stay(self, _event=None):
        """The person is comparing this page: the run must not take it away."""
        self.follow.set(False)

    def _wheel(self, event):
        if not self.wide:
            return None                                  # the window scrolls
        self._stay()
        up = getattr(event, "num", 0) == 4 or getattr(event, "delta", 0) > 0
        self.canvas.yview_scroll(-2 if up else 2, "units")
        return "break"

    # ---- loading
    def show(self, number):
        if self.book is None:
            return
        self.page = number
        self.number.set(str(number))
        self._asked = (*self.book, number, (max(40, self.canvas.winfo_width() - 8), max(40, self.canvas.winfo_height() - 8)), self.wide)
        self._start()

    def _start(self):
        if self._busy or self._asked is None:
            return
        asked, self._asked, self._busy = self._asked, None, True

        def work():
            try:
                self._done.append((asked, *load_page(*asked)))
            except Exception:                            # a thread that dies would leave the view waiting for ever
                self._done.append((asked, None, EMPTY))
        threading.Thread(target=work, daemon=True, name="yeone-page-view").start()
        self.card.after(30, self._wait)

    def _wait(self):
        if not self._done:
            self.card.after(30, self._wait)
            return
        asked, picture, text = self._done.pop()
        self._busy = False
        if self._asked is None and asked[:2] == self.book and asked[2] == self.page:
            self._draw(picture, text, same=self._shown == asked[:3])
            self._shown = asked[:3]
        self._start()

    def _draw(self, picture, text, same=False):
        from PIL import ImageTk
        places = self.canvas.yview()[0], self.text.yview()[0]
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        self.canvas.delete("all")
        self._photo = ImageTk.PhotoImage(picture, master=self.canvas) if picture is not None else None
        if self._photo is not None:
            tall = picture.height > height
            self.canvas.create_image(width // 2, 4 if tall else height // 2, image=self._photo, anchor="n" if tall else "center")
            self.canvas.configure(scrollregion=(0, 0, width, max(height, picture.height + 8)))
            self.canvas.yview_moveto(places[0] if same else 0)
        else:
            self.canvas.create_text(width // 2, height // 2, text="원본 그림을 불러오지 못했습니다.",
                                    fill=self.app.colors["MUTED"], font=self.app.fonts["BODY"])
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text, ("quiet",) if text in (EMPTY, BLANK) else ())
        self.text.configure(state="disabled")
        self.text.yview_moveto(places[1] if same else 0)

    def _resized(self, _event):
        if self._job is not None:
            self.card.after_cancel(self._job)
        self._job = self.card.after(180, self._redraw)

    def _redraw(self):
        self._job = None
        if self.page is not None:
            self.show(self.page)
