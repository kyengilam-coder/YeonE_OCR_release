"""Keep writer-owned OCR overlays across native reflow, without copying OCR typography."""
import json

import pytest

from yeone_ocr.ai_document_edit import Document, HH, _units, validate_plan
from yeone_ocr.blocks import Block
from yeone_ocr.collate.section_edit import _without_grade
from yeone_ocr.hwpx_builder import build_hwpx
from yeone_ocr.hwpx_writer import EDIT_PROVENANCE_PART
from yeone_ocr.pdf_reflow import layout_plan
from yeone_ocr.reading_marks import preserve_marks


def _source(tmp_path, text, spans, **options):
    path = tmp_path / "source.hwpx"
    build_hwpx([Block(type="para", text="앞 문단"), Block(type="para", text=text, spans=spans),
                Block(type="para", text="뒤 문단")], str(path), preset="basic", **options)
    return Document(path)


def _save(tmp_path, doc, plan):
    before = doc.path.read_bytes()
    target = tmp_path / "result.hwpx"
    preserve_marks(doc, doc.paragraphs[-2:-1], plan)
    changes, parts, _ = doc.stage([plan])
    doc.finish(changes, parts, target)
    assert doc.path.read_bytes() == before
    out = Document(target)
    assert out.paragraphs[-1].text == "뒤 문단"
    return out


def _runs(doc, paragraph):
    props = {c.get("id"): c for c in doc.header.iter(HH+"charPr")}
    refs = json.loads(doc.archive.entries[EDIT_PROVENANCE_PART])["grade_styles"]
    units = _units(doc.archive.locations[paragraph.id-1][1])
    result = []
    for ref, glyph in units:
        style = props[ref]
        if ref in refs:
            base = props[refs[ref]]
            assert _without_grade(style) == _without_grade(base)
        result.append((glyph, style, ref in refs))
    return result


def test_marks_survive_new_styles_new_punctuation_and_bold_names(tmp_path):
    doc = _source(tmp_path, "1.香草味甘，平。陶氏云：春日開花。",
                  [(2, 3, "green"), (3, 4, "blue"), (5, 6, "red"), (9, 10, "red_ctx")])
    selected = doc.paragraphs[-2:-1]
    groups = [("약물", "1.香草味甘，平。"), ("주해", "陶氏云：春日開花。")]
    rows = [(40, 70, 300, 12, groups[0][1]), (15, 90, 290, 10, groups[1][1])]
    out = _save(tmp_path, doc, layout_plan(doc, selected, rows, groups))
    body, note = out.paragraphs[-3:-1]
    assert body.text == "1. 香草 味甘, 平."
    marked = {glyph: style for p in (body, note) for glyph,style,grade in _runs(out, p) if grade}
    assert set(marked) == set("香草甘陶")
    for glyph, color, line in (("香", "#0B7A3B", "DOT"), ("草", "#1F4FBF", "DASH"),
                               ("陶", "#C00000", "SOLID")):
        style = marked[glyph]
        assert style.get("textColor") == color and style.find(HH+"bold") is not None
        underline = style.find(HH+"underline")
        assert underline.get("type") == "BOTTOM" and underline.get("shape") == line
    assert marked["草"].get("shadeColor") == "#E1EBFF"
    assert marked["甘"].get("shadeColor") == "#FFFF00"
    assert int(marked["陶"].get("height")) < int(marked["香"].get("height"))
    assert marked["香"].get("height") == _runs(out, body)[0][1].get("height")


def _literal(doc, texts):
    selected = doc.paragraphs[-2:-1]
    n = selected[0].id
    rows = [dict(base=n, style="", alignment="LEFT", page_break="flow",
                 pieces=[{"id": 0, "text": text}]) for text in texts]
    return validate_plan(dict(reply="", warnings=[], edits=[dict(start=n, end=n, rows=rows)]),
                         selected, doc.styles)


def test_reordered_identical_items_do_not_acquire_a_neighbors_review_color(tmp_path):
    doc = _source(tmp_path, "甲乙丙丁甲乙戊己", [(0, 2, "red"), (2, 3, "blue"), (6, 7, "green")])
    out = _save(tmp_path, doc, _literal(doc, ["戊己", "甲乙", "丙丁", "甲乙"]))
    assert [c for p in out.paragraphs[-5:-1] for c, _, flagged in _runs(out, p) if flagged] == ["戊", "丙"]


@pytest.mark.parametrize("simple, letters, shade, line", [
    (True, False, "#E1EBFF", "NONE"),
    (False, True, "none", "BOTTOM"),
    (True, True, "none", "NONE"),
])
def test_writer_display_modes_survive_without_inventing_extra_highlights(
        tmp_path, simple, letters, shade, line):
    doc = _source(tmp_path, "甲甲乙", [(0, 1, "blue")], simple=simple, review_letters=letters)
    out = _save(tmp_path, doc, _literal(doc, ["甲 甲乙"]))
    first, space, second, last = _runs(out, out.paragraphs[-2])
    assert first[2] and first[1].get("textColor") == "#1F4FBF"
    assert first[1].get("shadeColor") == shade
    assert first[1].find(HH+"underline").get("type") == line
    assert not any(item[2] for item in (space, second, last))


@pytest.mark.parametrize("manifest", [None, b"{", b'{"grade_styles":{"9":"7"}}'])
def test_color_alone_or_missing_provenance_is_not_a_review_mark(tmp_path, manifest):
    doc = _source(tmp_path, "甲乙丙", [(0, 1, "red")])
    if manifest is None:
        doc.archive.entries.pop(EDIT_PROVENANCE_PART)
    else:
        doc.archive.entries[EDIT_PROVENANCE_PART] = manifest
    plan = _literal(doc, ["甲 乙丙"])
    preserve_marks(doc, doc.paragraphs[-2:-1], plan)
    assert "_review_styles" not in plan["edits"][0]["rows"][0]
    assert not getattr(doc, "header_changed", False)
