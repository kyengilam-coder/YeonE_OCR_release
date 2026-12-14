"""Numbered contents must keep independent entries and never guess missing data."""
from types import SimpleNamespace as NS

import pytest

from yeone_ocr import publication_toc as toc


def _page():
    lines = []
    regions = []
    words = []
    for block in range(2):
        lines.append(NS(text="卷之一" if not block else "卷之二"))
        for i in range(3):
            y = 100 + block * 300 + i * 40
            parts = []
            for side in range(2):
                number = 10 + block * 6 + side * 3 + i
                x = 100 + side * 450
                title = "藥材" if number == 12 else "草"
                text = f"{number}.{title}…({number+10})"
                regions.append(dict(text=text, bbox=[y, x, y+20, x+350]))
                words.append((x, y, x+350, y+20, text))
                parts.append(text)
            lines.append(NS(text=" ".join(parts)))
    page = NS(number=2, rect=NS(width=1000, height=1000), get_text=lambda _: words)
    return page, dict(pdf_page=3, merged=dict(regions=regions)), lines


def test_volume_headings_end_columns_and_appendix_returns_to_one_column():
    page, record, lines = _page()
    lines.extend(NS(text=t) for t in ("附錄…(40)", "1. 附圖…(42)", "索引…(61)"))
    groups = toc.resolve_toc(page, record, lines)
    assert groups[0] == ("차례 제목", "卷之一")
    assert groups[7] == ("차례 제목", "卷之二")
    assert [t for role, t in groups if role == "오른쪽 차례 항목"] == [
        "13. 草\t(23)", "19. 草\t(29)"]
    assert [int(t.split(".")[0]) for role, t in groups if "항목" in role] == list(range(10, 22))
    assert groups[-3:] == [("차례 한 단", "附錄\t(40)"),
                           ("차례 한 단", "1. 附圖\t(42)"),
                           ("차례 한 단", "索引\t(61)")]


@pytest.mark.parametrize("issue", ["wrong page", "table", "missing", "duplicate", "changed",
                                   "unrelated line", "same column", "reverse"])
def test_disagreement_or_extra_text_keeps_previous_layout(issue):
    page, record, lines = _page()
    cells = record["merged"]["regions"]
    if issue == "wrong page":
        record["pdf_page"] += 1
    elif issue == "table":
        cells[0]["kind"] = "단순표"
    elif issue == "missing":
        cells.pop()
    elif issue == "duplicate":
        cells.append(cells[1])
    elif issue == "changed":
        lines[1].text = lines[1].text.replace("10.", "41.")
    elif issue == "unrelated line":
        lines.append(NS(text="이 문단은 사라지면 안 됩니다."))
    elif issue == "same column":
        cells[5]["bbox"] = [180, 100, 200, 450]
    elif issue == "reverse":
        cells[2]["bbox"] = [85, 100, 105, 450]
    assert toc.resolve_toc(page, record, lines) is None


def test_two_sources_required_for_a_missing_or_truncated_label():
    page, record, lines = _page()
    lines[3].text = lines[3].text.replace("藥材", "")
    records = {30: dict(merged=dict(print_page=22))}
    bodies = {30: (["12.藥材[1]"], records[30])}
    warnings = []
    groups = toc.resolve_toc(page, record, lines, warnings=warnings, all_records=records, bodies=bodies)
    assert not warnings
    assert groups[3] == ("차례 항목", "12. 藥材\t(22)")
    bodies[30] = (["12.草木[1]"], records[30])
    groups = toc.resolve_toc(page, record, lines, warnings=warnings, all_records=records, bodies=bodies)
    assert groups[3] == ("차례 항목", "12.\t(22)")
    assert len(warnings) == 1 and warnings[0].startswith("12번")
    bodies[30] = (["12.藥材[1]"], records[30])
    lines[3].text = lines[3].text.replace("12.", "12.木")
    assert toc.resolve_toc(page, record, lines, all_records=records, bodies=bodies)[3][1] == "12. 木\t(22)"


def test_only_confirmed_folios_repair_missing_or_partial_numbers():
    page, record, lines = _page()
    lines[1].text = lines[1].text.replace("…(20)", "").replace("…(23)", "…((3)")
    warnings = []
    groups = toc.resolve_toc(page, record, lines, warnings=warnings)
    assert not warnings
    assert groups[1][1] == "10. 草\t(20)"
    assert groups[4][1] == "13. 草\t(23)"
    page.get_text = lambda *_: []
    groups = toc.resolve_toc(page, record, lines, warnings=warnings)
    assert groups[1][1] == "10. 草"
    assert groups[4][1] == "13. 草\t(3)"
    assert len(warnings) == 2


def test_ink_evidence_never_interpolates_unknown_digits(monkeypatch):
    import numpy as np

    page, record, _ = _page()
    blank = np.zeros((10, 10), dtype=np.uint8)
    page.get_pixmap = lambda **kw: NS(width=10, height=10, samples=blank.tobytes())
    positions, ends = toc._positions(record["merged"]["regions"])
    glyphs = np.eye(8, dtype="float32")
    samples = iter([[glyphs[1], glyphs[2]], [glyphs[3], glyphs[4]], [glyphs[2], glyphs[1]],
                    [glyphs[3], glyphs[5]]])
    monkeypatch.setattr(toc, "_digits", lambda *_: next(samples))
    assert toc._measured(page, positions, ends, {10: "12", 11: "34", 12: "", 13: "3"}) == {12: "21"}


def test_wrapped_reference_keeps_its_column():
    page, record, lines = _page()
    lines[1].text = lines[1].text.replace("…(23)", "")
    lines[2].text = lines[2].text.replace(" 14.", " (23)\n14.")
    page.get_text = lambda *_: []
    assert toc.resolve_toc(page, record, lines)[4] == ("오른쪽 차례 항목", "13. 草\t(23)")
