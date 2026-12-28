"""Shared controls for document defaults and sparse, per-book overrides."""
import tkinter as tk
from tkinter import font as tkfont, ttk

from .document_format import DEFAULTS, FONTS, GROUPS, TITLE, clean
from .publication_styles import Appearance, PAPER_MM

_ALIGN = {"LEFT": "왼쪽", "CENTER": "가운데", "RIGHT": "오른쪽", "JUSTIFY": "양쪽"}
_FONT_NAMES = {
    "hangul": "한글", "hanja": "한자", "latin": "영문", "other": "기타 외국어", "symbol": "기호",
    "heading_hangul": "제목 한글", "heading_hanja": "제목 한자", "japanese": "일본어", "user": "사용자 영역",
}
_ROLES = {
    "title": ("책 제목", "本草"), "chapter": ("장제목", "제1장 本草"), "section": ("분류", "補益類"),
    "item": ("항목", "인삼 人蔘"), "note": ("주석", "1) 『藥類法象』 참조"),
    "summary": ("중앙 개요", "甘·微苦, 微溫. 歸脾·肺經."), "toc": ("차례 항목", "1. 人蔘  ······  12"),
    "caption": ("그림 설명", "그림 1. 인삼의 뿌리"), "quote": ("인용", "『藥類法象』에 이르기를"),
}
_INK, _TEAL, _WARN = "#102139", "#007865", "#8a5a00"


class _Page(ttk.Frame):
    """Keep keyboard traversal and the wheel inside the current tab on short screens."""

    def __init__(self, tabs, title, px):
        super().__init__(tabs, style="Panel.TFrame")
        tabs.add(self, text=title)
        cv = self.canvas = tk.Canvas(self, width=px(420), height=px(320), bg="white",
                                     borderwidth=0, highlightthickness=0)
        bar = ttk.Scrollbar(self, command=cv.yview)
        cv.configure(yscrollcommand=bar.set)
        cv.grid(row=0, column=0, sticky="nsew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)
        panel = self.panel = ttk.Frame(cv, style="Panel.TFrame", padding=px(10))
        window = cv.create_window(0, 0, window=panel, anchor="nw")

        def fit(event):
            cv.itemconfigure(window, width=cv.winfo_width())
            cv.configure(scrollregion=cv.bbox(window))
            if panel.winfo_reqheight() > cv.winfo_height():
                bar.grid(row=0, column=1, sticky="ns")
            else:
                bar.grid_remove()

        panel.bind("<Configure>", fit)
        cv.bind("<Configure>", fit)
        self.watch(cv)
        self.watch(panel)

    def watch(self, control):
        def wheel(event):
            self.canvas.yview_scroll(-1 if event.delta > 0 or event.num == 4 else 1, "units")
            return "break"

        def reveal(event):
            cv = self.canvas
            top = control.winfo_rooty() - cv.winfo_rooty()
            gap = min(0, top) or max(0, top + control.winfo_height() - cv.winfo_height())
            if gap:
                cv.yview_moveto((cv.canvasy(0) + gap) / max(1, self.panel.winfo_reqheight()))

        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            control.bind(sequence, wheel)
        control.bind("<<TraverseIn>>", reveal)


class FormatFields(ttk.Frame):
    """Only modified keys are saved. Showing inherited values never pins them to a book."""

    def __init__(self, parent, *, px, changed, inherited="기본"):
        super().__init__(parent)
        self.px, self.changed = px, changed
        self._inherited = inherited
        self._busy, self._timer, self._narrow = True, None, None
        self._fields, self._custom, self._traces = {}, set(), []
        self.tabs = ttk.Notebook(self)
        self.tabs.grid(row=0, column=0, sticky="nsew")
        self.columnconfigure(0, weight=3, uniform="split")
        self.rowconfigure(0, weight=1)
        self.body, self.fonts, self.roles, self.paper = (
            _Page(self.tabs, title, px) for title in ("본문", "글꼴", "문단별", "용지"))
        self._current = self.body
        self._grid(self.body, self.body.panel, "", (
            ("body", "글자 크기 (pt)", [i / 2 for i in range(18, 31)]),
            ("line", "줄 간격 (%)", range(140, 201)),
            ("tracking", "자간 (%)", range(-10, 11)), ("ratio", "장평 (%)", range(85, 116)),
            ("align", "정렬", _ALIGN), ("indent", "첫 줄 들여쓰기 (글자)", [i / 2 for i in range(7)]),
            ("before", "문단 위 (pt)", range(51)), ("after", "문단 아래 (pt)", [0, 1, 2, 2.2, *range(3, 51)]),
            ("review", "검수 색", {False: "숨기기", True: "표시하기"}),
        ))
        heads = ttk.Frame(self.body.panel, style="Panel.TFrame")
        heads.grid(row=9, column=0, columnspan=2, sticky="ew")
        self._grid(self.body, heads, "", (("running", "머리말 (책·장 제목)", {True: "넣기", False: "넣지 않기"}),
                                          ("cover", "표지 (AI 편집)", {True: "만들기", False: "만들지 않기"}),
                                          ("contents", "차례 (AI 편집)", {True: "새 쪽 번호로 만들기", False: "원본 차례 그대로"}),
                                          *([(TITLE, "책 제목 (표지·머리말)", ())] if inherited == "공통" else [])))
        families = sorted({name for name in tkfont.families(self) if not name.startswith("@")}, key=str.casefold)
        self._installed = {name.casefold() for name in families}
        for row, (key, title) in enumerate(_FONT_NAMES.items()):
            self._field(self.fonts, self.fonts.panel, row, key, title, families)
        self._make_roles()
        size = ttk.Frame(self.paper.panel, style="Panel.TFrame")
        size.pack(fill="x", padx=px(5), pady=px(3))
        self._field(self.paper, size, 0, "paper", "용지 크기", {k: k for k in PAPER_MM})
        margins = ttk.Frame(self.paper.panel, style="Panel.TFrame")
        margins.pack(fill="x")
        self._grid(self.paper, margins, "", (
            (f"margin_{key}", f"{name} 여백 (mm)", range(10, 41))
            for key, name in (("left", "왼쪽"), ("right", "오른쪽"), ("top", "위"), ("bottom", "아래"))))
        ttk.Label(self.paper.panel, style="Hint.TLabel", text="머리말과 꼬리말에 각각 15 mm를 더 남깁니다. AI가 편집한 책은 용지를 고르지 않으면 B5로 만듭니다.").pack(
            anchor="w", padx=px(5), pady=px(10))
        self._preview_tab = ttk.Frame(self.tabs)
        self._preview_tab.columnconfigure(0, weight=1)
        self._preview_tab.rowconfigure(0, weight=1)
        self._preview = _Preview(self, px)
        self._preview.grid(row=0, column=1, padx=(px(12), 0), sticky="nsew")
        self.tabs.bind("<<NotebookTabChanged>>", self._switch)
        self.bind("<Configure>", self._fit)
        self.set_values({}, DEFAULTS)

    def _grid(self, page, panel, prefix, rows):
        for i, (key, title, choices) in enumerate(rows):
            cell = ttk.Frame(panel, style="Panel.TFrame")
            col = i % 2
            panel.columnconfigure(col, weight=1, uniform="pair")
            cell.grid(row=i // 2, column=col, sticky="ew", padx=self.px(5), pady=self.px(3))
            self._field(page, cell, 0, prefix + key, title, choices)

    def _field(self, page, parent, row, key, title, choices):
        font = key in FONTS
        labels = choices if isinstance(choices, dict) else {}
        values = list(labels.values()) if labels else choices if font else [f"{n:g}" for n in choices]
        var = tk.StringVar(self)
        label = ttk.Label(parent, text=title, style="Field.TLabel")
        entry = ttk.Combobox(parent, textvariable=var, values=values, width=6, height=12,
                             state="readonly" if labels else "normal")
        if font:
            def match_fonts():
                query = var.get().strip().casefold()
                matches = [] if not query or query in self._installed else [v for v in values if query in v.casefold()]
                entry.configure(values=matches or values)

            entry.configure(postcommand=match_fonts)
        restore = ttk.Button(parent, style="Link.TButton", width=5, command=lambda: self._restore([key]))
        parent.columnconfigure(1 if font else 0, weight=1)
        label.grid(row=row, column=0, sticky="w", padx=(0, self.px(5)))
        entry.grid(row=row if font else 1, column=1 if font else 0, sticky="ew", pady=self.px(2))
        restore.grid(row=row if font else 1, column=2 if font else 1, padx=(self.px(3), 0))
        for control in (label, entry, restore):
            page.watch(control)
        self._fields[key] = var, label, restore, labels, entry
        self._traces.append((var, var.trace_add("write", lambda *_: self._edit(key))))

    def _make_roles(self):
        host = self.roles.panel
        top = ttk.Frame(host, style="Panel.TFrame")
        top.pack(fill="x", padx=self.px(5), pady=self.px(4))
        self.group = ttk.Combobox(top, state="readonly", values=list(GROUPS.values()), width=14)
        self.group.pack(side="left", fill="x", expand=True)
        self.group.current(0)
        self.roles.watch(self.group)
        self.group.bind("<<ComboboxSelected>>", self._show_group)
        self._restore_group = ttk.Button(top, text="이 문단 서식 복원", style="Link.TButton",
                                         command=lambda: self._restore(self._group_keys()))
        self._restore_group.pack(side="right", padx=(self.px(8), 0))
        self.roles.watch(self._restore_group)
        self._panels = {}
        for group in GROUPS:
            panel = self._panels[group] = ttk.Frame(host, style="Panel.TFrame")
            self._grid(self.roles, panel, group + "_", (
                ("pt", "글자 크기 (pt)", [i / 2 for i in range(14, 85)]),
                ("line", "줄 간격 (%)", range(100, 221)),
                ("align", "정렬", _ALIGN), ("bold", "굵기", {False: "보통", True: "굵게"}),
                ("before", "문단 위 (pt)", range(61)), ("after", "문단 아래 (pt)", range(61))))
        self._panels[self._group()].pack(fill="x")
        ttk.Label(host, text="자동은 원본 분석과 본문 크기에 따라 정해집니다.",
                  style="Hint.TLabel").pack(side="bottom", anchor="w", padx=self.px(5), pady=self.px(8))

    def _group(self):
        return tuple(GROUPS)[self.group.current()]

    def _group_keys(self):
        prefix = self._group() + "_"
        return {key for key in self._custom if key.startswith(prefix)}

    def _show_group(self, event):
        for name, panel in self._panels.items():
            if name != self._group():
                panel.pack_forget()
        self._panels[self._group()].pack(fill="x")
        self._refresh()

    def _display(self, key, settings):
        if key not in settings:
            return "자동"
        value = settings[key]
        labels = self._fields[key][3]
        if labels:
            return labels[value]
        return str(value).removesuffix(".0") if key not in FONTS else value

    def set_values(self, values, base):
        settings = clean(values)
        self._base = DEFAULTS | clean(base)
        self._custom = set(settings)
        self._busy = True
        for key, (var, *_) in self._fields.items():
            var.set(self._display(key, settings if key in settings else self._base))
            self._mark(key)
        self._busy = False
        self._refresh()

    def _mark(self, key):
        var, label, restore, _, _ = self._fields[key]
        active = key in self._custom
        restore.configure(text="복원" if active else self._inherited, state="normal" if active else "disabled")
        missing = key in FONTS and var.get() != "자동" and var.get().strip().casefold() not in self._installed
        label.configure(foreground=_WARN if missing else _TEAL if active else _INK)

    def _edit(self, key):
        if self._busy:
            return
        var, _, _, labels, _ = self._fields[key]
        raw = var.get().strip()
        same = raw == self._display(key, self._base)
        if key == TITLE and not raw:
            same = True
        if not same and key in self._base and key not in FONTS and not labels:
            try:
                same = float(raw) == self._base[key]
            except ValueError:
                pass  # Incomplete number. Keep the field editable and offer restore.
        if same and key != "paper":                       # a chosen sheet is kept: the AI edition would take B5
            self._custom.discard(key)
        else:
            self._custom.add(key)
        self._mark(key)
        self._refresh()
        self.changed()

    def _restore(self, keys):
        self._busy = True
        for key in keys:
            self._custom.discard(key)
            self._fields[key][0].set(self._display(key, self._base))
            self._mark(key)
        self._busy = False
        self._refresh()
        self.changed()

    def reset(self):
        self._restore(self._custom.copy())

    def get_values(self):
        result = {}
        for key, (var, label, _, labels, entry) in self._fields.items():
            if key not in self._custom:
                continue
            raw = var.get().strip()
            try:
                if labels:
                    value = next(k for k, text in labels.items() if raw == text)
                elif key == TITLE or key in FONTS and raw:
                    value = raw
                else:
                    value = float(raw)
                result.update(clean({key: value}))
            except (ValueError, StopIteration):
                group = GROUPS.get(key.partition("_")[0], "")
                name = f"{group} {label['text']}".strip()
                if labels or key in FONTS or key == TITLE:
                    raise ValueError(f"‘{name}’ 값을 확인하세요.") from None
                choices = entry["values"]
                step = "0.5 단위로 " if key in ("body", "indent") else ""
                raise ValueError(f"‘{name}’에 {choices[0]}~{choices[-1]} 값을 {step}입력하세요.") from None
        return result

    def _fit(self, event):
        narrow = event.width < self.px(685)
        # Compute the hint width from the outer frame. Using the label's own
        # column creates a 1 px resize loop for long missing-font warnings in Tk.
        preview_width = event.width if narrow else event.width * 2 // 5 - self.px(12)
        self._preview.message.configure(wraplength=max(self.px(80), preview_width - self.px(36)))
        if self._narrow is narrow:
            return
        self._narrow = narrow
        self._preview.grid_forget()
        if narrow:
            self.columnconfigure(1, weight=0, uniform="")
            self.tabs.add(self._preview_tab, text="미리보기")
            self._preview.grid(in_=self._preview_tab, row=0, column=0, sticky="nsew")
        else:
            if str(self._preview_tab) in self.tabs.tabs():
                self.tabs.select(self._current)
                self.tabs.forget(self._preview_tab)
            self.columnconfigure(1, weight=2, uniform="split")
            self._preview.grid(row=0, column=1, padx=(self.px(12), 0), sticky="nsew")

    def _switch(self, event):
        tab = self.nametowidget(self.tabs.select())
        if tab is not self._preview_tab:
            self._current = tab
        self._refresh()

    def destroy(self):
        self._cancel()
        for var, trace in self._traces:
            var.trace_remove("write", trace)
        super().destroy()

    def _cancel(self):
        if self._timer is not None:
            self.after_cancel(self._timer)
            self._timer = None

    def _refresh(self):
        self._restore_group.configure(state="normal" if self._group_keys() else "disabled")
        self._cancel()
        self._timer = self.after_idle(self._update_preview)

    def _update_preview(self):
        self._timer = None
        try:
            values = self._base | self.get_values()
        except ValueError as exc:
            self._preview.message.configure(text=str(exc), foreground="#b3212f")
            return
        missing = {values[key].casefold() for key in FONTS if key in values} - self._installed
        self._preview.render(values, self._current is self.paper, self._group() if self._current is self.roles else None)
        notice = "실제 조판은 한글에서 확인하세요."
        if missing:
            notice = f"설치되지 않은 글꼴 {len(missing)}개가 있어 대체 글꼴로 보일 수 있습니다."
        elif self._current is self.fonts:
            notice = "이름 일부를 입력해 글꼴을 찾으세요."
        elif self._current is self.body and (values["tracking"] or values["ratio"] != 100):
            notice = f"자간 {values['tracking']}%와 장평 {values['ratio']}%는 한글에서 적용됩니다."
        self._preview.message.configure(text=notice, foreground=_WARN if missing else "#475a70")


class _Preview(ttk.Frame):
    """Render a small specimen in native Tk fonts using the export style calculations."""

    def __init__(self, parent, px):
        super().__init__(parent, style="Panel.TFrame", padding=px(16), width=px(292), height=px(320))
        self.px = px
        self.grid_propagate(False)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.title = ttk.Label(self, style="CardTitle.TLabel")
        self.title.grid(row=0, column=0, sticky="w")
        self.detail = ttk.Label(self, style="Hint.TLabel", foreground=_TEAL)
        self.detail.grid(row=1, column=0, sticky="w", pady=(px(3), px(10)))
        self.text = tk.Text(self, width=1, height=1, bg="white", fg=_INK, wrap="char",
                            highlightthickness=0, borderwidth=0, takefocus=False)
        self._bar = ttk.Scrollbar(self, command=self.text.yview)
        self.text.configure(yscrollcommand=self._scroll)
        self.diagram = tk.Canvas(self, bg="#f3f7fa", highlightthickness=0, width=1, height=1)
        self.diagram.bind("<Configure>", self._draw_paper)
        self.message = ttk.Label(self, style="Hint.TLabel", width=1, wraplength=px(235))
        self.message.grid(row=3, column=0, sticky="ew", pady=(px(10), 0))

    def _scroll(self, first, last):
        self._bar.set(first, last)
        visible = self._bar.winfo_manager() == "grid"
        if self.text.winfo_manager() and (float(first) > 0 or float(last) < 1):
            if not visible:
                self._bar.grid(row=2, column=1, sticky="ns")
        elif visible:
            self._bar.grid_remove()

    def render(self, values, paper, group):
        if paper:
            self._page = values
            self.text.grid_remove()
            self._bar.grid_remove()
            self.diagram.grid(row=2, column=0, sticky="nsew")
            self._draw_paper()
            return
        self.diagram.grid_remove()
        text = self.text
        text.grid(row=2, column=0, sticky="nsew")
        text.configure(state="normal")
        text.delete("1.0", "end")
        style = Appearance(values["body"], values["line"], values)
        role, sample = _ROLES[group or "chapter"]
        current = role if group else "본문"
        size, leading, _, _ = style.metrics(current)
        self.title.configure(text=f"{GROUPS.get(group, '본문')} 미리보기")
        self.detail.configure(text=f"{size / 100:g} pt   ·   {leading}%   ·   {_ALIGN[style.align(current)]}")

        def paragraph(name, runs):
            height, line, before, after = style.metrics(name)
            pixels = self.px(round(height / 75))
            gap = max(0, round(pixels * (line / 100 - 1.2)))
            justify = {"RIGHT": "right", "CENTER": "center"}.get(style.align(name), "left")
            text.tag_configure(name, justify=justify, spacing1=self.px(round(before / 75)),
                               spacing2=gap, spacing3=self.px(round(after / 75)),
                               lmargin1=round(pixels * style.indent) if name == "본문" else 0)
            for script, words in runs:
                tag = name + script
                font = (style.face(name, script), -pixels, "bold" if style.bold(name) else "normal")
                text.tag_configure(tag, font=font)
                text.insert("end", words, (name, tag))
            text.insert("end", "\n", (name, tag))

        runs = []
        for char in sample:
            script = "hanja" if "\u3400" <= char <= "\u9fff" else "hangul"
            if runs and runs[-1][0] == script:
                runs[-1] = (script, runs[-1][1] + char)
            else:
                runs.append((script, char))
        paragraph(role, runs)
        paragraph("본문", (("hangul", "인삼"), ("hanja", "(人蔘)"), ("hangul", "의 성질과 쓰임을 여러 문헌에서 살펴본다.")))
        paragraph("본문", (("symbol", "◎  "), ("hanja", "甘·微苦, 微溫. 歸脾·肺經.")))
        paragraph("본문", (("latin", "Panax ginseng   Vol. 1"), ("other", "   α β"), ("japanese", "   かな")))
        text.delete("end-2c", "end-1c")  # The widget supplies the final paragraph break.
        if values["review"]:
            start = text.search("蔘", "1.0")
            text.tag_configure("검수", foreground="#c00000")
            text.tag_add("검수", start, f"{start} + 1 char")
        text.configure(state="disabled")

    def _draw_paper(self, event=None):
        page, canvas = self._page, self.diagram
        paper = page["paper"]
        width, height = PAPER_MM[paper]
        self.title.configure(text=f"{paper} 용지 미리보기")
        self.detail.configure(text=f"{width} × {height} mm")
        canvas.delete("all")
        w, h = canvas.winfo_width(), canvas.winfo_height()
        scale = min((w - self.px(16)) / width, (h - self.px(16)) / height)
        if scale <= 0:
            return
        x, y = (w - width * scale) / 2, (h - height * scale) / 2
        canvas.create_rectangle(x, y, w - x, h - y, fill="white", outline="#b9c9d7")
        left, right = x + page["margin_left"] * scale, w - x - page["margin_right"] * scale
        top, bottom = y + page["margin_top"] * scale, h - y - page["margin_bottom"] * scale
        canvas.create_rectangle(left, top, right, bottom, fill="#f3f7fa", outline="#dbe4eb")
        canvas.create_rectangle(left, top + 15 * scale, right, bottom - 15 * scale,
                                fill="#e3f7f2", outline=_TEAL, dash=(3, 3))
