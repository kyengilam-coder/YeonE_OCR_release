"""Publication reflow uses box boundaries, never text replacements from OCR."""
from collections import Counter
from copy import deepcopy

import pytest

from yeone_ocr.publication_body import classify


def _page(rows, texts=None):
    regions = [{"bbox": [y, x, y+h, r], "kind": "본문", "reading_direction": "가로",
                "paragraphs": [{"columns": [{"text": text}]}]} for y,x,h,r,text in rows]
    return (texts or ["".join(row[-1] for row in rows)], {"merged": {"regions": regions}})


def _glyphs(texts):
    return Counter("".join("".join(texts).split()))


def test_distinguishes_heading_property_text_note_and_margin():
    rows = [
        (110, 150, 33, 270, "卷之三"), (188, 410, 25, 590, "花部"),
        (231, 198, 25, 280, "白花"), (267, 202, 17, 855, "上品。味"),
        (300, 150, 18, 420, "甘，平。"), (346, 200, 21, 850, "曰：花"),
        (350, 910, 82, 948, "卷之三"), (380, 150, 20, 850, "色白。"),
        (450, 912, 44, 948, "二七"), (740, 200, 20, 850, "①在山中。"),
        (800, 196, 16, 224, "①"), (801, 230, 16, 850, "山：高"),
        (825, 151, 17, 290, "地。"), (849, 194, 16, 850, "②次注。"),
    ]
    texts = ["卷之三花部白花上品. 味甘, 平. 曰: 花卷之三色", "白. 二七①在山中. ①山: 高地. ②次注."]
    pages = {5: _page(rows, texts)}
    original = deepcopy(pages)
    got = classify(pages)[5]
    assert got == [("권제목", "卷之三"), ("분류", "花部"), ("항목", "白花"),
                   ("약성 개요", "上品. 味甘, 平."), ("본문", "曰: 花色白."),
                   ("본문", "①在山中."), ("주석", "① 山: 高地."), ("주석", "②次注."),
                   ("쪽머리", "卷之三 二七")]
    assert _glyphs(texts) == _glyphs(t for _, t in got)
    assert pages == original


def test_joins_wrapped_lines_and_stops_at_back_matter_or_missing_page():
    start = _page([(100, 150, 26, 250, "卷之四"), (154, 190, 20, 850, "前文未完")])
    body = _page([(140, 150, 20, 850, "接上"), (170, 150, 20, 850, "文。"),
                  (201, 200, 20, 850, "另一段。")])
    back = _page([(160, 150, 30, 275, "附錄"), (205, 199, 23, 850, "頁末。")])
    result = classify({6: start, 7: body, 8: back, 9: body, 12: body})
    assert set(result) == {6, 7}
    assert result[7] == [("계속", "接上文。"), ("본문", "另一段。")]


def test_detects_multiple_articles_and_keeps_evidence_in_name():
    rows = [(110,190,25,250,"白①石"), (150,190,19,850,"味甘，平。"),
            (183,190,23,850,"初文。"), (222,190,25,290,"赤石"),
            (250,190,17,850,"下品。"), (280,194,20,850,"次文。")]
    assert classify({1: _page(rows)})[1] == [
        ("항목", "白①石"), ("약성 개요", "味甘，平。"), ("본문", "初文。"),
        ("항목", "赤石"), ("약성 개요", "下品。"), ("본문", "次文。")]


def test_no_guess_on_unrelated_or_table_records():
    rows = [(110, 150, 33, 270, "卷之三"), (188, 198, 25, 850, "正文。")]
    table = _page(rows)
    table[1]["merged"]["regions"][1]["table_rows"] = [{"cells": []}]
    assert classify({1: _page(rows, ["卷之一別文。"]), 2: table,
                     3: (["本文"], {"merged": {"regions": []}})}) == {}


def test_detached_final_character_moves_only_when_boxes_touch():
    rows = [(100, 140, 33, 270, "卷之七"), (221, 820, 28, 860, "色"),
            (225, 200, 20, 819, "花有三"), (260, 140, 21, 400, "也。")]
    assert classify({7: _page(rows)})[7][-1] == ("본문", "花有三色也。")
    rows[1] = (221, 710, 28, 860, "色")
    assert classify({7: _page(rows)}) == {}


@pytest.mark.parametrize("text", ["1. 青味辛。", "1. 青味辛。3. 黑味甘。", "1. 참조. 2. 다음."])
def test_numbers_alone_do_not_create_articles(text):
    assert classify({1: ([text], None)}) == {}


def test_numbered_articles_without_geometry_preserve_all_text():
    text = "前文. 8. 石味甘, 平. 9. 水味辛, 平."
    assert classify({8: ([text], None)})[8] == [
        ("계속", "前文."), ("본문", "8. 石味甘, 平."), ("본문", "9. 水味辛, 平.")]
