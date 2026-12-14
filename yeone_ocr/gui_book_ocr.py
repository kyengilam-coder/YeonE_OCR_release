"""Per-PDF recognition and document choices. AI and cost controls remain global."""

import tkinter as tk
from pathlib import Path
from tkinter import ttk
from typing import ClassVar

from .state import BOOK_DOCUMENT, BOOK_OCR

_FIELDS = (
    ("local_profile", "인식 문자", ("traditional", "simplified", "mixed")),
    ("local_columns", "왼쪽 단 먼저", ("on", "off")),
    ("local_line_verification", "줄 재확인", ("on", "off")),
)


def effective(app, key, fallback, overrides=None):
    """Return the effective profile key or boolean, preserving the common setting for images."""
    if overrides is None:
        overrides = vars(app).get("_book_overrides") or {}
    value = overrides.get(key)
    if value in (None, "default") or vars(app).get("_active_input") == 2:
        return fallback
    source = getattr(app, "pdf", None)
    if callable(source) and Path(source() or "").suffix.lower() != ".pdf":
        return fallback
    if key == "local_profile" and value in ("traditional", "simplified", "mixed"):
        return value
    if key in (*BOOK_OCR[1:], *BOOK_DOCUMENT) and value in ("on", "off"):
        return value == "on"
    return fallback


class BookOCRFields:
    """Draft choices for the book dialog. The owner commits values on save."""

    fields = _FIELDS
    variables: ClassVar[dict[str, str]] = {}

    def __init__(self, parent, app):
        from .gui import DEFAULTS, LOCAL_PROFILE_LABELS

        frame = ttk.Frame(parent, style="Panel.TFrame")
        frame.pack(fill="x")
        self.controls = {}
        overrides = vars(app).get("_book_overrides") or {}
        for index, (key, label, choices) in enumerate(self.fields):
            frame.columnconfigure(index, weight=4 if index == 0 else 3, uniform="ocr")
            pad = (8 if index else 0, 0)
            ttk.Label(frame, text=label, style="Field.TLabel").grid(row=0, column=index, sticky="w", padx=pad)
            box = ttk.Combobox(frame, width=1, state="readonly")
            box.grid(row=1, column=index, sticky="ew", padx=pad, pady=(2, 0))
            self.controls[key] = box
            common = vars(app).get(self.variables.get(key, "v_" + key))
            default = vars(app).get("cfg", {}).get(key, DEFAULTS[key])

            def refresh(*_, box=box, key=key, choices=choices, common=common, default=default):
                value = common.get() if common is not None else default
                if key == "local_profile":
                    current = next(
                        (LOCAL_PROFILE_LABELS[k] for k in choices if value in (k, LOCAL_PROFILE_LABELS[k])),
                        LOCAL_PROFILE_LABELS["traditional"],
                    )
                    labels = tuple(LOCAL_PROFILE_LABELS[k] for k in choices)
                else:
                    current = "켬" if value else "끔"
                    labels = ("이 책에서 켜기", "이 책에서 끄기")
                selected = box.current()
                box.configure(values=(f"공통 · {current}", *labels))
                box.current(max(0, selected))

            refresh()
            if overrides.get(key) in choices:
                box.current(1 + choices.index(overrides[key]))
            if isinstance(common, tk.Variable):
                token = common.trace_add("write", refresh)
                box.bind("<Destroy>", lambda event, var=common, t=token: var.trace_remove("write", t))

    def values(self):
        return {key: ("default", *choices)[max(0, self.controls[key].current())] for key, _, choices in self.fields}

    def set_busy(self, busy):
        for box in self.controls.values():
            box.configure(state="disabled" if busy else "readonly")


class BookDocumentFields(BookOCRFields):
    fields = (
        ("join_pages", "쪽 사이 문단 잇기", ("on", "off")),
        ("page_breaks", "원본 쪽 나누기", ("on", "off")),
        ("docx", "DOCX 함께 만들기", ("on", "off")),
    )
    variables: ClassVar[dict[str, str]] = {"join_pages": "v_join", "page_breaks": "v_pb"}
