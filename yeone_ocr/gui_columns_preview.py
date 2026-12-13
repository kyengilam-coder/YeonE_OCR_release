"""Draw native HWPX column groups as selectable text in the Tk preview."""
from itertools import zip_longest
import re
from tkinter import font as tkfont
from weakref import proxy

from .ai_document_pages import _glyph_width

_HEADINGS = ("제목", "표제", "획수", "색인 부호")


class _Layout:
    """A single set of styles and resize binding per preview, shared by all pages."""

    def __init__(self, widget):
        self.widget = proxy(widget)
        default = tkfont.Font(root=widget, font=widget.cget("font"))
        self.family = default.actual("family")
        self.faces = {}
        self.width = 0
        widget.tag_configure("column-divider", foreground="#b5c5d7")
        self.resize(widget.winfo_width() if widget.winfo_width() > 1 else widget.winfo_reqwidth())
        widget.bind("<Configure>", lambda e: self.resize(e.width), add="+")

    def resize(self, width):
        if width <= 1 or self.width == width:
            return
        self.width = width
        end = max(180, width - 44)
        gap = min(24, end // 20)
        self.room = end // 2 - gap
        for left in (False, True):
            for right in (False, True):
                tab = (self.room // 2 if left else 2, "center" if left else "left",
                       self.room, "right", end // 2, "center",
                       end - self.room // 2 if right else end - self.room,
                       "center" if right else "left", end, "right")
                self.widget.tag_configure(f"pair-{int(left)}{int(right)}", tabs=tab,
                                          tabstyle="tabular", spacing1=2, spacing3=2)
        for align in ("left", "center", "right"):
            self.widget.tag_configure("single-" + align, justify=align, tabs=(end, "right"),
                                      spacing1=4, spacing3=3)

    def style(self, p):
        match = re.search(r"(\d+(?:\.\d+)?)·(\d+)", p.style)
        point = min(21, max(8, round(float(match[1])))) if match else 12
        heading = any(role in p.style for role in _HEADINGS)
        key = (point, heading)
        if key not in self.faces:
            face = tkfont.Font(root=self.widget, family=self.family, size=point,
                               weight="bold" if heading else "normal")
            name = f"column-{point}-{'heading' if heading else 'body'}"
            self.widget.tag_configure(name, font=face)
            self.faces[key] = name, face, max(face.measure("漢"), face.measure("가"), 1)
        return self.faces[key]

    def cells(self, rows):
        for p in rows:
            font, _, em = self.style(p)
            centered = p.alignment == "CENTER" or any(t in p.style for t in _HEADINGS)
            # A reference is right-aligned on the last physical line only.
            label, _, number = p.text.partition("\t")
            reference = number.replace("\t", " ")
            limit = max(3, self.room / em - 1)
            parts = label.split("\n")
            for index, part in enumerate(parts):
                number = reference if index == len(parts) - 1 else ""
                i = 0
                used = 0
                for j, char in enumerate(part):
                    advance = _glyph_width(char)
                    if used + advance > limit:
                        yield part[i:j], "", font, centered
                        i, used = j, 0
                    used += advance
                if number and used + sum(map(_glyph_width, number)) + 1 > limit:
                    yield part[i:], "", font, centered
                    part, i = "", 0
                yield part[i:], number, font, centered


def insert_columns(widget, change):
    """Append one change to a writable Text. HWPX paragraphs stay in column order."""
    layout = getattr(widget, "_column_layout", None)
    if layout is None:
        layout = widget._column_layout = _Layout(widget)
    pieces = []

    def single(rows):
        for p in rows:
            font, _, _ = layout.style(p)
            align = p.alignment.lower()
            if align not in ("center", "right"):
                align = "left"
            pieces.extend((p.text + "\n", ("single-" + align, font)))

    after = change.after
    start = 0
    for first, right, last in change.columns:
        single(after[start:first])
        left_cells = layout.cells(after[first:right])
        right_cells = layout.cells(after[right:last+1])
        blank = ("", "", "column-divider", False)
        for a, b in zip_longest(left_cells, right_cells, fillvalue=blank):
            row = f"pair-{int(a[3])}{int(b[3])}"
            pieces.extend(("\t" + a[0] + "\t" + a[1], (row, a[2]),
                           "\t│", (row, "column-divider"),
                           "\t" + b[0] + ("\t" + b[1] if b[1] else "") + "\n", (row, b[2])))
        start = last + 1
    single(after[start:])
    if pieces:
        widget.insert("end", *pieces)
