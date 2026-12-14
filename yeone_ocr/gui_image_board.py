"""Image OCR. Select pages against the actual input and edit a copy of its page order."""

from __future__ import annotations

import hashlib
import os
import threading
import tkinter as tk
from collections import OrderedDict
from pathlib import Path
from tkinter import messagebox, ttk

from .gui_preview import ImageInputPreview, preview_image, rounded_path
from .runtime import safe_output_path


def _scope(numbers):
    """Compress the zero-based marks into the OCR entry's one-based page syntax."""
    ranges = []
    for page in sorted(numbers):
        if ranges and page == ranges[-1][1]:
            ranges[-1][1] += 1
        else:
            ranges.append([page + 1, page + 1])
    return ",".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)


def _arranged_copy(path, order, stamp):
    """Reorder losslessly in a single write. Never replace an existing source or result."""
    from .bundle_files import publish
    from .pdfio import open_pdf

    source = Path(path)

    def check_source():
        info = source.stat()
        if stamp != (info.st_mtime_ns, info.st_size):
            raise ValueError("원본이 변경됐습니다. 이미지를 다시 열고 순서를 확인해 주세요.")

    check_source()
    digest = hashlib.sha256(os.fsencode(source.name) + b"\0")
    with source.open("rb") as stream:
        for part in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(part)
    digest.update(b"\0order\0" + ",".join(map(str, order)).encode("ascii"))
    name = f"이미지정리-{digest.hexdigest()[:20]}.pdf"
    output = safe_output_path(source.with_name(name), source)

    def build(temp):
        with open_pdf(str(source)) as doc:
            if not order or len(set(order)) != len(order) or min(order) < 0 or max(order) >= len(doc):
                raise ValueError("이미지 쪽 순서가 유효하지 않습니다.")
            doc.select(order)
            doc.save(str(temp), garbage=1, no_new_id=True)

    return publish(output, build, check_source)[0]


class _PageGrid(ttk.Frame):
    """Scrollable thumbnail grid shared by the input card and the page order dialog.

    Only visible thumbnails are decoded, at most one per Tk event loop turn. A
    reorder changes positions, not the source page used for the thumbnail cache.
    """

    def __init__(self, parent, board, choose, move, *, edit=False):
        super().__init__(parent, style="Panel.TFrame")
        self.board = board
        self.choose, self.move, self.edit = choose, move, edit
        self.order, self.marked = (), set()
        self.focus = 0
        self.cols = 1
        self.cell = board.px(138 if edit else 96)
        self.row = board.px(166 if edit else 114)
        self.photos = OrderedDict()
        self.pending = self.paint = self.drag = None
        self.cv = cv = tk.Canvas(self, bg=board.C["PANEL"], width=1, height=1, takefocus=True,
                                 relief="flat", bd=0, highlightthickness=0, cursor="hand2")
        self.bar = ttk.Scrollbar(self, command=self._scroll)
        cv.configure(yscrollcommand=self.bar.set)
        cv.pack(side="left", expand=True, fill="both")
        cv.bind("<Configure>", self._resize)
        cv.bind("<Map>", self._resize)
        cv.bind("<MouseWheel>", self._wheel)
        cv.bind("<Button-4>", lambda _: self._wheel(None, -1))
        cv.bind("<Button-5>", lambda _: self._wheel(None, 1))
        cv.bind("<ButtonPress-1>", self._press)
        cv.bind("<B1-Motion>", self._motion)
        cv.bind("<ButtonRelease-1>", self._release)
        for key in ("Left", "Right", "Up", "Down", "Home", "End", "space"):
            cv.bind("<" + key + ">", self._key)
        cv.bind("<Destroy>", self._cancel)

    def _cancel(self, _event=None):
        for event in (self.pending, self.paint):
            if event is not None:
                self.after_cancel(event)
        self.pending = self.paint = None
        if _event is not None:
            self.photos.clear()

    def _scroll(self, *args):
        self.cv.yview(*args)
        self._schedule()

    def _wheel(self, event, step=None):
        self._scroll("scroll", step or (-1 if event.delta > 0 else 1), "units")
        return "break"

    def _key(self, event):
        step = {"Left": -1, "Right": 1, "Up": -self.cols, "Down": self.cols,
                "Home": -len(self.order), "End": len(self.order), "space": 0}[event.keysym]
        destination = min(max(0, self.focus + step), len(self.order) - 1)
        if destination >= 0:
            if self.edit and event.state & 4:
                self.move(self.focus, destination)
            else:
                self.choose(destination, event.keysym == "space", bool(event.state & 1))
        return "break"

    def _hit(self, event):
        if not 0 <= event.y < self.cv.winfo_height():
            return None
        col = event.x // self.cell
        index = int(self.cv.canvasy(event.y) // self.row) * self.cols + col
        if 0 <= index < len(self.order) and 0 <= col < self.cols:
            return index
        return None

    def _press(self, event):
        self.cv.focus_set()
        self.drag = self._hit(event)

    def _motion(self, event):
        if self.drag is None:
            return
        cv = self.cv
        cv.delete("target")
        if event.y < 0 or event.y >= cv.winfo_height():
            self._scroll("scroll", -1 if event.y < 0 else 1, "units")
            return
        target = self._hit(event)
        if target is not None and target != self.drag:
            x, y = target % self.cols * self.cell, target // self.cols * self.row
            cv.create_rectangle(x + 3, y + 3, x + self.cell - 3, y + self.row - 3,
                                outline=self.board.C["SEAL"], width=self.board.px(3), tags="target")

    def _release(self, event):
        self.cv.delete("target")
        start, self.drag = self.drag, None
        end = self._hit(event)
        if end is None or start is None:
            return
        if start != end:
            self.move(start, end)
        else:
            mark = event.x % self.cell < self.board.px(34) and self.cv.canvasy(event.y) % self.row < self.board.px(34)
            self.choose(end, mark or bool(event.state & 4), bool(event.state & 1))

    def update_pages(self, order, focus, marked=(), *, reveal=True):
        self.order, self.focus, self.marked = order, focus, marked
        if reveal:
            self._resize()
        else:
            self._schedule()

    def _resize(self, _event=None):
        cv = self.cv
        n = len(self.order)
        width, height = cv.winfo_width(), cv.winfo_height()
        if n == 0 or width <= 1 or height <= 1:
            return
        if self.bar.winfo_manager():
            width += self.bar.winfo_width()
        minimum = self.board.px(126 if self.edit else 88)
        self.cols = max(1, width // minimum)
        if ((n + self.cols - 1) // self.cols) * self.row > height:
            if not self.bar.winfo_manager():
                self.bar.pack(side="right", fill="y")
            width -= self.bar.winfo_reqwidth()
            self.cols = max(1, width // minimum)
        else:
            self.bar.pack_forget()
        self.cell = max(1, width // self.cols)
        extent = (n + self.cols - 1) // self.cols * self.row
        cv.configure(scrollregion=(0, 0, width, extent))
        y = self.focus // self.cols * self.row
        top = cv.canvasy(0)
        if y < top:
            cv.yview_moveto(y / extent)
        elif y + self.row > top + height:
            cv.yview_moveto((y + self.row - height) / extent)
        self._schedule()

    def _schedule(self):
        self._cancel()
        self.paint = self.after_idle(self._paint)

    def _paint(self):
        self.paint = None
        cv, b = self.cv, self.board
        if not cv.winfo_ismapped():
            return
        p, colors = b.px, b.C
        cv.delete("all")
        top = max(0, int(cv.canvasy(0) // self.row))
        bottom = int(cv.canvasy(cv.winfo_height() - 1) // self.row) + 1
        jobs = []
        for i in range(top * self.cols, min(len(self.order), bottom * self.cols)):
            page = self.order[i]
            x, y = i % self.cols * self.cell, i // self.cols * self.row
            cx, cy = x + self.cell // 2, y + (self.row - p(22)) // 2
            current = i == self.focus
            corners = rounded_path(x+p(3), y+p(3), x+self.cell-p(3), y+self.row-p(3), p(9))
            cv.create_polygon(*corners, fill=colors["SEAL_SOFT" if current else "QUIET"],
                              outline=colors["SEAL" if current else "LINE"], width=p(2 if current else 1))
            caption = f"{i+1}  ·  원본 {page+1}" if self.edit else str(i+1)
            cv.create_text(cx, y + self.row - p(16), text=caption, font=b.fonts.get("CAP"),
                           fill=colors["SEAL_HI" if current else "MUTED"])
            if not self.edit:
                r = p(16)
                active = i in self.marked
                x0, y0 = x + p(10), y + p(10)
                cv.create_polygon(*rounded_path(x0, y0, x0+r, y0+r, p(4)),
                                  outline=colors["SEAL" if active else "EDGE"],
                                  fill=colors["SEAL" if active else "FIELD"], tags="check")
                if active:
                    cv.create_line(x0+p(3), y0+p(8), x0+p(7), y0+p(12), x0+p(13), y0+p(4),
                                   fill=colors["PANEL"], width=p(2), tags="check")
            if page in self.photos:
                self.photos.move_to_end(page)
                self._place(page, cx, cy)
            else:
                jobs.append((page, cx, cy))
        if jobs:
            self.pending = self.after(1, self._decode, jobs)

    def _place(self, page, cx, cy):
        if self.photos[page] is None:
            self.cv.create_text(cx, cy, text="?", fill=self.board.C["MUTED"])
        else:
            self.cv.create_image(cx, cy, image=self.photos[page])
            self.cv.tag_raise("check")

    def _decode(self, jobs):
        self.pending = None
        if not self.cv.winfo_ismapped() or vars(self.board.app).get("_bundle_in_progress"):
            return
        from PIL import ImageTk
        page, x, y = jobs.pop(0)
        size = (self.board.px(108 if self.edit else 70), self.row - self.board.px(42))
        try:
            with preview_image(self.board._path, size, page) as image:
                self.photos[page] = ImageTk.PhotoImage(image, master=self.cv)
        except (IndexError, ValueError, RuntimeError, OSError, tk.TclError):
            self.photos[page] = None
        self._place(page, x, y)
        limit = max(32, (self.cv.winfo_height() // self.row + 2) * self.cols)
        while len(self.photos) > limit:
            self.photos.popitem(last=False)
        if jobs:
            self.pending = self.after(1, self._decode, jobs)


class ImageBoard(ImageInputPreview):
    """Current image at left, selectable page thumbnails at right."""

    def __init__(self, parent, *, app, pages, **kwargs):
        self.app, self.pages = app, pages
        self.anchor = 0
        self._restore = self._sheet = None
        super().__init__(parent, **kwargs)
        self.C = dict({"SEAL": "#007865", "SEAL_HI": "#005e53", "SEAL_SOFT": "#e3f7f2",
                       "SEAL_LINE": "#94d9ca", "HERO": "#0d213b"}, **self.C)
        self.canvas.pack_forget()
        self.canvas.configure(width=1)
        self.columnconfigure(0, weight=5, uniform="board")
        self.columnconfigure(1, weight=6, uniform="board")
        self.canvas.grid(row=0, column=0, columnspan=2, sticky="nsew")
        self.grid_view = _PageGrid(self, self, self._choose, self._edit)
        self.strip = self.grid_view.cv
        for name in ("<Control-v>", "<Control-V>", "<<Paste>>"):
            self.strip.bind(name, kwargs["paste"])
        self.actions = ttk.Frame(self, style="Panel.TFrame")
        self.summary = ttk.Label(self.actions, width=1, style="Hint.TLabel")
        self.summary.pack(side="left", fill="x", expand=True)
        self.edit_button = ttk.Button(self.actions, text="순서 편집…", style="Small.TButton",
                                      cursor="hand2", width=0, command=self._edit)
        self.edit_button.pack(side="right")
        self._pages_trace = pages.trace_add("write", self._selection_changed)
        self.bind("<Map>", self._schedule)
        for key in ("Left", "Right"):
            self.canvas.bind(f"<{key}>", lambda _, k=key: self._change_page(-1 if k == "Left" else 1))

    def _busy(self):
        return any(vars(self.app).get(k) for k in ("running", "_planning", "_closing", "_update_installing"))

    def _update_navigation(self):
        # During super().__init__ the canvas still belongs to pack.
        if not hasattr(self, "grid_view"):
            return
        many = self._page_count > 1
        self.canvas.grid_configure(columnspan=1 if many else 2)
        if not many:
            for widget in (self.navigation, self.grid_view, self.actions):
                widget.grid_remove()
            return
        pad = self.px(6)
        self.navigation.grid(row=1, column=0, sticky="ew", pady=(pad, 0))
        self.grid_view.grid(row=0, column=1, sticky="nsew", padx=(self.px(12), 0))
        self.actions.grid(row=1, column=1, sticky="ew", padx=(self.px(12), 0), pady=(pad, 0))
        self.page_label.configure(text=f"{self._page_index + 1} / {self._page_count}쪽")
        self.previous_button.configure(state="normal" if self._page_index else "disabled")
        self.next_button.configure(state="normal" if self._page_index + 1 < self._page_count else "disabled")

    def _draw(self):
        if vars(self.app).get("_bundle_in_progress"):
            self._pending = None
            return
        before = self._path, self._stamp
        super()._draw()
        if before != (self._path, self._stamp):
            self.anchor = 0
            self.grid_view.photos.clear()
            self.grid_view._cancel()
        if self._restore is not None and self._path == self._restore[0]:
            _, index = self._restore
            self._restore = None
            if self._page_count and index != self._page_index:
                self._change_page(index - self._page_index)
        if not self._path:
            self._empty()
        self.sync()

    def _empty(self):
        cv, p, colors, fonts = self.canvas, self.px, self.C, self.fonts
        w, h = cv.winfo_width(), cv.winfo_height()
        if w < 2 or h < 2:
            return
        cv.delete("all")
        cv.create_polygon(*rounded_path(1, 1, w-1, h-1, p(12)), fill=colors["QUIET"],
                          outline=colors["SEAL" if self._focused() else "SEAL_LINE"], width=p(1))
        x, y = w // 2, h // 2
        # A small stack of image prints, rendered at native screen scale.
        cy = y - p(58)
        cv.create_oval(x-p(29), cy-p(29), x+p(29), cy+p(29), fill=colors["SEAL_SOFT"], outline="")
        for d in (-3, 2):
            a, b = x + int(d*self.scale), cy + int(d*self.scale)
            cv.create_polygon(*rounded_path(a-p(14), b-p(11), a+p(14), b+p(11), p(4)),
                              fill=colors["FIELD"], outline=colors["SEAL"], width=p(2))
        cv.create_line(a-p(10), b+p(6), a-p(3), b-p(1), a+p(1), b+p(3), a+p(5), b-p(1),
                       a+p(10), b+p(5), width=p(2), fill=colors["SEAL"])
        cv.create_oval(a+p(5), b-p(7), a+p(9), b-p(3), fill=colors["SEAL"], outline="")
        drop = vars(self.app).get("_image_drop_enabled")
        title = "이미지 파일이나 폴더를 여기로 끌어놓으세요" if drop else "이미지를 고르거나 캡처를 붙여넣으세요"
        cv.create_text(x, y-p(7), text=title, font=fonts.get("SECTION", "TkDefaultFont"), fill=colors["INK"])
        cv.create_text(x, y+p(19), text="Win + Shift + S로 캡처한 뒤 여기에 Ctrl + V",
                       font=fonts.get("CAP", "TkSmallCaptionFont"), fill=colors["MUTED"])
        if self.empty_widget is not None:
            cv.create_window(x, y+p(63), window=self.empty_widget)

    def _selection(self):
        spec = self.pages.get().strip()
        if not spec:
            return set()
        from .pdfio import parse_pages
        try:
            return {n-1 for n in parse_pages(spec, self._page_count)}
        except ValueError:
            return set()

    def _selection_changed(self, *_):
        if self._page_count > 1:
            self.sync(reveal=False)

    def sync(self, *, reveal=True):
        if self._page_count <= 1:
            return
        marked = self._selection()
        self.grid_view.update_pages(range(self._page_count), self._page_index, marked, reveal=reveal)
        summary = f"선택한 {len(marked)}쪽만 OCR" if marked else "체크하면 선택한 쪽만 OCR"
        if not marked and self.pages.get().strip():
            summary = "쪽 범위를 확인하세요"
        self.summary.configure(text=summary)
        self.edit_button.configure(state="disabled" if self._busy() else "normal")

    def _choose(self, i, toggle=False, extend=False):
        if self._busy() or self._path != self.variable.get().strip():
            return
        self._change_page(i - self._page_index)
        if toggle or extend:
            marked = self._selection()
            if extend:
                marked.update(range(min(self.anchor, i), max(self.anchor, i)+1))
            else:
                marked.symmetric_difference_update({i})
            self.pages.set(_scope(marked))
        if not extend:
            self.anchor = i
        self.sync()

    def _edit(self, start=None, end=None):
        if self._busy() or self._path != self.variable.get().strip() or self._page_count < 2:
            return
        if self._sheet is not None and self._sheet.winfo_exists():
            self._sheet.lift()
            return
        self._sheet = _OrderSheet(self)
        if start is not None:
            self._sheet.move(start, end)

    def _commit(self, order, focus):
        app = self.app
        if self._busy() or self._path != self.variable.get().strip() or app._active_input != 2:
            return
        marked = self._selection()
        pages = _scope(i for i, source in enumerate(order) if source in marked)
        source, stamp = self._path, self._stamp
        app._bundle_in_progress = app._bundle_reset_pages = True
        app._bundle_append = False
        app._set_running(True)
        app.v_status.set("새 이미지 묶음을 저장하고 있습니다…")
        for button in (app.b_stop, app.b_stop2):
            button.configure(state="disabled")
        app._worker = threading.Thread(target=_save_order, args=(app.q, source, stamp, order, pages, focus),
                                       daemon=True, name="image-order")
        app._worker.start()

    def finish_order(self, output, error, pages, focus):
        """Called by App._poll on Tk's thread. Failed saves leave old input and marks intact."""
        app = self.app
        if output:
            self._restore = (str(output), focus)
        app._bundle_msg("done", output, error, "이미지 순서를 새 묶음에 저장했습니다. 원본은 유지됩니다.\n")
        if output and app.pdf() == str(output):
            from .gui import write_config
            self.pages.set(pages)
            app._remember_inputs()
            write_config(app)

    def _destroyed(self, event):
        if event.widget is self:
            self.pages.trace_remove("write", self._pages_trace)
        super()._destroyed(event)


def _save_order(queue, source, stamp, order, pages, focus):
    # Keep all Tk state on the main thread, even during shutdown.
    try:
        output = _arranged_copy(source, order, stamp)
    except Exception as exc:  # noqa: BLE001 - release the GUI lock for every decoder or filesystem failure
        queue.put(("image_order", None, f"이미지 순서를 저장하지 못했습니다.\n{exc}", "", 0))
    else:
        queue.put(("image_order", output, None, pages, focus))


class _OrderSheet(tk.Toplevel):
    """Keep a draft in memory, then commit all moves/removals together."""

    def __init__(self, board):
        super().__init__(board.winfo_toplevel())
        self.withdraw()
        self.title("이미지 순서 편집")
        owner = board.winfo_toplevel()
        self.transient(owner)
        self.board = board
        self.source = (board._path, board._stamp)
        p, colors, fonts = board.px, board.C, board.fonts
        self.configure(bg=colors["PANEL"])
        self.original = list(range(board._page_count))
        self.order = self.original.copy()
        self.undo_stack = []
        self.index = board._page_index
        self.caption = tk.Label(self, bg=colors["HERO"], fg=colors["FIELD"], anchor="w",
                                padx=p(20), pady=p(15), font=fonts.get("SECTION"))
        self.caption.pack(fill="x")
        toolbar = ttk.Frame(self, style="Panel.TFrame")
        toolbar.pack(fill="x", padx=p(16), pady=p(12))
        self.up = self._button(toolbar, "↑ 앞쪽", lambda: self.move(self.index, self.index-1))
        self.down = self._button(toolbar, "↓ 뒤쪽", lambda: self.move(self.index, self.index+1))
        self.remove = self._button(toolbar, "빼기", self.remove_page)
        self.undo = self._button(toolbar, "되돌리기", self.undo_change)
        ttk.Label(toolbar, text="이미지를 끌어 순서를 바꿀 수 있습니다", style="Hint.TLabel").pack(side="right")
        foot = ttk.Frame(self, style="Panel.TFrame")
        foot.pack(side="bottom", fill="x", padx=p(16), pady=p(14))
        self.save = self._button(foot, "새 묶음 적용", self.commit, "right", "Ink.TButton")
        self._button(foot, "취소", self.destroy, "right")
        ttk.Label(foot, text="원본과 이전 판독 기록은 그대로 보관합니다.", style="Hint.TLabel").pack(side="left")
        self.grid_view = _PageGrid(self, board, self.choose, self.move, edit=True)
        self.grid_view.pack(fill="both", expand=True, padx=p(15))
        self.bind("<Escape>", lambda _: self.destroy())
        self.bind("<Delete>", lambda _: self.remove_page())
        self.bind("<Control-z>", lambda _: self.undo_change())
        width = min(p(840), self.winfo_screenwidth()-p(48))
        height = min(p(686), self.winfo_screenheight()-p(100))
        x = max(0, min(self.winfo_screenwidth()-width, owner.winfo_rootx()+(owner.winfo_width()-width)//2))
        y = max(p(32), min(self.winfo_screenheight()-height-p(45), owner.winfo_rooty()+(owner.winfo_height()-height)//2))
        self.minsize(min(width, p(580)), min(height, p(360)))
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.choose(self.index)
        self.deiconify()
        self.grab_set()
        self.grid_view.cv.focus_set()

    def destroy(self):
        if self.board._sheet is self:
            self.board._sheet = None
        super().destroy()

    def _button(self, parent, label, command, side="left", style="Small.TButton"):
        button = ttk.Button(parent, text=label, command=command, style=style, width=0, cursor="hand2")
        button.pack(side=side, padx=self.board.px(3))
        return button

    def choose(self, index, *_):
        self.index = index
        self.grid_view.update_pages(self.order, index)
        self.caption.configure(text=f"이미지 순서 편집     {index+1} / {len(self.order)}쪽")
        for button, enabled in ((self.up, index > 0), (self.down, index+1 < len(self.order)),
                                (self.remove, len(self.order) > 1), (self.undo, bool(self.undo_stack)),
                                (self.save, self.order != self.original)):
            button.configure(state="normal" if enabled else "disabled")

    def move(self, start, end):
        if start != end and 0 <= end < len(self.order):
            self.undo_stack.append((start, end, self.order[start]))
            self.order.insert(end, self.order.pop(start))
            self.choose(end)

    def remove_page(self):
        if len(self.order) > 1:
            self.undo_stack.append((self.index, None, self.order.pop(self.index)))
            self.choose(min(self.index, len(self.order)-1))

    def undo_change(self):
        if self.undo_stack:
            start, end, page = self.undo_stack.pop()
            if end is not None:
                self.order.pop(end)
            self.order.insert(start, page)
            self.choose(start)

    def commit(self):
        board = self.board
        if (board._path, board._stamp) != self.source or board._busy():
            messagebox.showinfo("이미지 순서 편집", "현재 원본과 작업 상태를 다시 확인해 주세요.", parent=self)
            return
        if (
            board.pages.get().strip()
            and not board._selection().intersection(self.order)
            and not messagebox.askokcancel(
                "이미지 순서 편집", "선택한 OCR 쪽이 남지 않습니다. 남은 쪽 전체를 범위로 설정할까요?", parent=self
            )
        ):
            return
        self.destroy()
        board._commit(self.order, self.index)
