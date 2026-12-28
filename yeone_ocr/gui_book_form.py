"""Draft controls for the selected PDF. Representative AI pages stay in the analysis tab."""

import re
import tkinter as tk
from tkinter import ttk

from .book_output import LAYOUT_LABELS
from .gui_book_ocr import BookDocumentFields, BookOCRFields
from .document_format import book_settings
from .gui_hwpx_layout import TypographyFields, restriction
from .state import target_pages


def section(parent, title, note=""):
    """Use the main window’s card surfaces without changing the process-wide Tk theme."""
    px = parent.winfo_toplevel().px
    card = ttk.Frame(parent, style="Card.TFrame", padding=(px(16), px(14)))
    card.pack(fill="x", pady=(0, px(12)))
    head = ttk.Frame(card, style="Panel.TFrame")
    head.pack(fill="x", pady=(0, px(10)))
    tk.Frame(head, width=px(3), background="#007865").pack(side="left", fill="y", pady=2, padx=(0, 8))
    ttk.Label(head, text=title, style="Section.TLabel").pack(side="left")
    if note:
        ttk.Label(head, text=note, style="Hint.TLabel").pack(side="left", padx=(14, 0))
    body = ttk.Frame(card, style="Panel.TFrame")
    body.pack(fill="x")
    return body


class BookForm:
    def __init__(self, owner, frame):
        from .gui import MODE_LABELS, YU_POLICY_LABELS, book_place

        self.owner = owner
        app = owner.app
        self.controls = []
        self.sources = []

        def copy_value(name, default):
            source = vars(app).get(name)
            var = tk.BooleanVar if type(default) is bool else tk.StringVar
            draft = var(frame, source.get() if source is not None else default)
            if source is not None:
                self.sources.append((source, draft))
            return draft

        self.pages = copy_value("v_pages", "")
        self.offset = copy_value("v_off", "")
        self.mode = copy_value("v_mode", MODE_LABELS["auto"])
        self.layout = copy_value("v_layout", LAYOUT_LABELS["flow"])
        self.yu = copy_value("v_yu_policy", YU_POLICY_LABELS["classical"])
        self.bold = copy_value("v_bold", True)
        self.refine = copy_value("v_hwpx_auto_layout", True)

        reading = section(frame, "판독 범위와 방식", "인식 문자와 단·줄 설정은 로컬 OCR에 적용합니다.")
        row = ttk.Frame(reading, style="Panel.TFrame")
        row.pack(fill="x")
        for n in (0, 1, 2):
            row.columnconfigure(n, weight=(4, 3, 3)[n], uniform="main")
        for n, (title, var) in enumerate(
            (("PDF 쪽 범위  ·  비우면 전체", self.pages), ("인쇄 쪽수 보정", self.offset), ("읽기 방향", self.mode))
        ):
            pad = (8 if n else 0, 0)
            ttk.Label(row, text=title, style="Field.TLabel").grid(row=0, column=n, sticky="w", padx=pad)
            if n == 2:
                field = ttk.Combobox(
                    row, textvariable=var, values=tuple(MODE_LABELS.values()), width=1, state="readonly"
                )
            else:
                field = ttk.Entry(row, textvariable=var, width=1)
            field.grid(row=1, column=n, sticky="ew", padx=pad, pady=(2, 8))
            self.controls.append(field)
        self.ocr = BookOCRFields(reading, app)
        row = ttk.Frame(reading, style="Panel.TFrame")
        row.pack(fill="x", pady=(8, 0))
        review = ttk.Checkbutton(row, text="원본과 대조해 오독과 각주 뒤 쪽 경계 검수", variable=owner.source_review)
        review.pack(side="left")
        self.controls.append(review)
        ttk.Label(row, text="쪽 범위 예시   1-5, 8", style="Hint.TLabel").pack(side="right")

        styling = section(frame, "HWPX 편집")
        row = ttk.Frame(styling, style="Panel.TFrame")
        row.pack(fill="x")
        check = ttk.Checkbutton(row, text="편집 정교화", variable=self.refine, command=self.toggle)
        check.pack(side="left")
        self.hint = ttk.Label(row, wraplength=owner.px(510), style="Hint.TLabel")
        self.hint.pack(side="left", padx=(12, 0))
        self.controls.append(check)
        from .gui_document_format import open_book
        line = ttk.Frame(styling, style="Panel.TFrame")
        line.pack(fill="x", pady=(6, 0))
        self.format_button = ttk.Button(line, text="문서 서식…", command=lambda: open_book(app, owner=owner))
        self.format_button.pack(side="left")
        self.controls.append(self.format_button)
        self.format_summary = ttk.Label(line, style="Hint.TLabel")
        self.format_summary.pack(side="left", padx=(12, 0))
        self.typography = TypographyFields(styling, app)
        self.typography.configure(style="Panel.TFrame")
        for label in self.typography.winfo_children():
            if isinstance(label, ttk.Label):
                label.configure(style="Field.TLabel")
        self.typography.pack(anchor="w", pady=(7, 8))
        self.controls.extend(
            w for w in self.typography.winfo_children() if isinstance(w, (ttk.Combobox, ttk.Checkbutton))
        )
        self.documents = BookDocumentFields(styling, app)
        row = ttk.Frame(styling, style="Panel.TFrame")
        row.pack(fill="x", pady=(10, 0))
        ttk.Label(row, text="于/於 표기", style="Field.TLabel").pack(side="left")
        yu = ttk.Combobox(
            row, textvariable=self.yu, values=tuple(YU_POLICY_LABELS.values()), state="readonly", width=1
        )
        yu.pack(side="left", fill="x", expand=True, padx=(8, 12))
        bold = ttk.Checkbutton(row, text="양식 적용 시 획 굵기 측정", variable=self.bold)
        bold.pack(side="left")
        self.controls.extend((yu, bold))
        ttk.Label(
            frame,
            text="‘공통’은 전체 설정을 따릅니다. AI 전송 범위와 재판독 요청은 저장하지 않습니다.",
            style="PageHint.TLabel",
            wraplength=owner.px(700),
        ).pack(anchor="w", padx=4)
        path = (vars(app).get("_book") or {}).get("dir")
        if path:
            ttk.Label(
                frame, text=f"저장 위치   {book_place(path)}", style="PageHint.TLabel", wraplength=owner.px(700)
            ).pack(anchor="w", padx=4, pady=(3, 0))

    def watch(self, traces):
        # The dialog is non-modal. A later edit on the main screen wins.
        for source, draft in self.sources:
            token = source.trace_add("write", lambda *_, v=source, d=draft: d.set(v.get()))
            traces.append((source, token))
        for var in (
            self.mode,
            self.refine,
            self.layout,
            self.owner.template,
            self.owner.hwpx_rules["hwpx_original_text"],
            self.owner.hwpx_rules["hwpx_source_typography"],
            self.owner.hwpx_rules["hwpx_review_colors"],
            self.typography.body,
            self.typography.line,
            self.typography.review,
        ):
            traces.append((var, var.trace_add("write", self.refresh)))
        self.refresh()

    def toggle(self):
        if self.refine.get() and self.layout.get() in (LAYOUT_LABELS["page"], LAYOUT_LABELS["source"]):
            self.layout.set(LAYOUT_LABELS["flow"])

    def refresh(self, *_):
        from .gui import MODE_LABELS, _label_key

        app = self.owner.app
        if "v_hwpx_auto_layout" not in vars(app):
            return
        count = len(self.typography.overrides())
        scope = f"이 책에서 {count}개 항목 지정" if count else "공통 서식 사용 중"
        self.format_summary.configure(text=f"{scope}   ·   글꼴, 문단별 모양, 용지")
        rules = self.owner._hwpx_values()
        layout = _label_key(LAYOUT_LABELS, self.layout.get())
        reason = restriction(app, rules=rules, mode=_label_key(MODE_LABELS, self.mode.get()), layout=layout)
        if reason:
            text = f"{reason} 설정이 우선하여 정교화를 적용하지 않습니다."
        elif layout not in ("flow", "auto"):
            text = "양식·출력에서 편집용 HWPX를 선택하면 적용됩니다."
        elif not self.refine.get():
            text = "기본 편집을 사용합니다. 정교화 서식은 보관됩니다."
        elif self.typography.review.get() and not rules["hwpx_review_colors"]:
            text = "검수 색을 쓰려면 고급 편집에서 검수 등급 글자색을 켜세요."
        else:
            text = "제목과 문단, 목차를 한글에서 고치기 쉽게 정리합니다."
        self.hint.configure(text=text)

    def _editor_choice(self):
        """The main window's own check box; this form has none, and must not lose it."""
        flag = vars(self.owner.app).get("v_hwpx_editor_ai")
        return {} if flag is None else {"hwpx_editor_ai": bool(flag.get())}

    def values(self):
        from .gui import MODE_LABELS, YU_POLICY_LABELS, _label_key

        return dict(
            pages=self.pages.get().strip(),
            print_offset=self.offset.get().strip(),
            mode=_label_key(MODE_LABELS, self.mode.get()),
            layout=_label_key(LAYOUT_LABELS, self.layout.get()),
            yu_policy=_label_key(YU_POLICY_LABELS, self.yu.get()),
            bold_split=self.bold.get(),
            hwpx_auto_layout=self.refine.get(),
            **self._editor_choice(),
            **book_settings(self.typography.overrides()),
            **self.ocr.values(),
            **self.documents.values(),
        )

    def validate(self):
        pages = self.pages.get().strip()
        if pages:
            try:
                if not target_pages(self.owner.pdf, pages):
                    raise ValueError("지정한 범위에 읽을 쪽이 없습니다.")
            except (ValueError, OSError, RuntimeError) as exc:
                raise ValueError(f"PDF 쪽 범위를 확인하세요. {exc}") from exc
        offset = self.offset.get().strip()
        if offset and not re.fullmatch(r"[+-]?\d+", offset):
            raise ValueError("인쇄 쪽수 보정에는 정수를 입력하세요. 예를 들어 5 또는 -3을 쓸 수 있습니다.")

    def set_busy(self, busy):
        for control in self.controls:
            control.configure(
                state="disabled" if busy else ("readonly" if isinstance(control, ttk.Combobox) else "normal")
            )
        self.ocr.set_busy(busy)
        self.documents.set_busy(busy)
