"""Preview on the native Tcl interpreter where available."""
from types import SimpleNamespace
from tkinter import TclError, Tk
from tkinter.scrolledtext import ScrolledText

import pytest

from yeone_ocr.ai_document_edit import Paragraph
from yeone_ocr.gui_columns_preview import insert_columns


@pytest.fixture
def widget():
    try:
        root = Tk()
    except TclError as exc:
        pytest.skip(str(exc))
    root.withdraw()
    try:
        yield ScrolledText(root, width=90, wrap="char", padx=12)
    finally:
        root.destroy()


def row(text, style="차례 항목 12·145", align="LEFT"):
    return Paragraph(1, "section0", text, "원본 " + style, align, True)


def test_aligned_pairs_and_surrounding_rows(widget):
    after = (row("목차", "차례 제목 15·145", "CENTER"), row("一畫", "색인 획수 15.5·150", "CENTER"),
             row("青芝\t(218)"), row("人蔘\t46"), row("단 사이"),
             row("黃芪\t96"), row("兩畫", "색인 획수 15.5·150", "CENTER"), row("끝"))
    insert_columns(widget, SimpleNamespace(after=after, columns=((1, 3, 3), (5, 6, 6))))
    text = widget.get("1.0", "end-1c")
    assert text.splitlines() == ["목차", "\t一畫\t\t│\t人蔘\t46", "\t青芝\t(218)\t│\t",
                                 "단 사이", "\t黃芪\t96\t│\t兩畫", "끝"]
    assert "single-center" in widget.tag_names("1.0")
    assert "pair-10" in widget.tag_names("2.0")
    assert "pair-01" in widget.tag_names("5.0")
    assert "column-16-heading" in widget.tag_names("2.1")
    assert str(widget.tag_cget("pair-10", "tabs")).count("right") == 2


def test_wrapping_and_style_reuse(widget):
    rows = (row("가나다라" * 24 + "\t(601)"), row("木香", "약재 항목 11.5·145"))
    change = SimpleNamespace(after=rows, columns=((0, 1, 1),))
    insert_columns(widget, change)
    first = widget.get("1.0", "end-1c")
    assert first.count("木香") == first.count("(601)") == 1
    assert first.count("가") == 24 and first.count("│") > 1
    initial = widget.bind("<Configure>")
    for _ in range(87):
        insert_columns(widget, change)
    assert widget.bind("<Configure>") == initial
    assert widget.get("1.0", "end-1c") == first * 88
