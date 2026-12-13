"""Recover two-column prose without substituting OCR text for staged HWPX text."""
from collections import Counter
from dataclasses import replace

import pymupdf
import pytest
from hwpx import HwpxDocument

from yeone_ocr.ai_document_edit import Document, Paragraph
from yeone_ocr.reading_columns import reading_groups


LEFT = ["아침의 기록", "길가의 나무 아래에 내려앉은", "작은 새를 보고 잠시 멈췄다.",
        "낮이 되자 마을 사람들이", "나루터에서 배를 기다렸다."]
RIGHT = ["해가 지고 나면 강을 건너는", "작은 배의 불빛이 보이곤", "했다. 마을은 금세 조용해졌다.",
         "별이 떠오르자 언덕으로", "사람들이 다시 모여들었다."]


def _p(t):
    return Paragraph(1, "s", t, "", "LEFT", True)


def _sample(left=LEFT, right=RIGHT):
    regions = []
    for j, pair in enumerate(zip(left, right)):
        for i, text in enumerate(pair):
            x = 100 + 430*i
            y = 120 + 38*j
            indent = (j == 1 and not i) or j == 3
            title = j == 0 and not i
            regions.append({"kind": "제목" if title else "본문", "reading_direction": "가로",
                            "bbox": [y, x+25*indent, y+24, x+360],
                            "title_text": text if title else "",
                            "paragraphs": [] if title else [{"columns": [{"text": text}]}]})
    rec = {"merged": {"regions": regions}}
    return rec, (_p("".join(a+b for a, b in zip(left, right))),)


@pytest.mark.parametrize("order", ["rows", "columns"])
def test_independent_streams_preserve_korean_words_and_use_paragraph_indents(order):
    rec, selected = _sample()
    if order == "columns":
        selected = tuple(_p(s) for s in LEFT + RIGHT)
    pairs = reading_groups(rec, selected)
    assert pairs == [("소제목", LEFT[0]), ("본문", " ".join(LEFT[1:3])), ("본문", " ".join(LEFT[3:])),
                     ("오른쪽 이어지는 본문", " ".join(RIGHT[:3])), ("본문", " ".join(RIGHT[3:]))]


def test_ocr_script_is_used_only_for_alignment_and_english_wraps_keep_hyphens():
    left = ["산행", "沿着山路走到桥边，看见", "远方的云和树林。", "经过小村便是古城，", "人们在门前等候。"]
    right = ["The old bridge crosses", "the water near a well-", "known garden.",
             "In early summer, the river", "flows through bright fields."]
    rec, rows = _sample(left, right)
    source = rows[0].text.replace("桥边，看见", "橋邊, 看見").replace("远方", "遠方").replace("树林", "樹林")
    pairs = reading_groups(rec, (_p(source),))
    assert pairs[1][1] == "沿着山路走到橋邊, 看見遠方的云和樹林。"
    assert pairs[3][1] == "The old bridge crosses the water near a well-known garden."
    assert Counter("".join(source.split())) == Counter("".join("".join(t.split()) for _,t in pairs))


def test_pdf_word_geometry_without_record_maps_real_staged_hwpx(tmp_path):
    left = ["A morning walk through", "the village began at dawn.", "Many travellers had arrived", "before the morning train."]
    right = ["Beside the old station", "a small crowd waited.", "The town woke up early", "on this particular morning."]
    source = tmp_path / "stage.hwpx"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("".join(a+b for a,b in zip(left, right)))
        doc.save_to_path(source)
    selected = Document(source).paragraphs[-1:]
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=450, height=500)
        for j, pair in enumerate(zip(left, right)):
            for x, text in zip((32, 245), pair):
                page.insert_text((x+16*(j==2), 72+18*j), text, fontsize=11)
        page.insert_text((220, 478), "18")
        groups = reading_groups(None, selected, page=page)
    assert [t for _,t in groups] == [" ".join(side[i:i+2]) for side in (left,right) for i in (0,2)]
    assert [i for i,(role,_) in enumerate(groups) if role.startswith("오른쪽 ")] == [2]


def test_ocr_paragraph_blocks_do_not_collapse_real_paragraph_breaks():
    texts = [" ".join(side[i:i+2]) for side in (LEFT[1:], RIGHT) for i in (0, 2)]
    record = {"merged": {"regions": [
        {"bbox": [100,x,320,x+350], "paragraphs": [{"columns": [{"text": t}]} for t in texts[i:i+2]]}
        for x,i in [(90,0), (540,2)]]}}
    assert [t for _,t in reading_groups(record, (_p("".join(texts)),))] == texts


@pytest.mark.parametrize("issue", ["protected", "wrong_text", "missing", "table", "vertical",
                                   "one_column", "crossing", "numbered", "hanging", "formula", "mixed_sections"])
def test_fails_closed_on_incomplete_or_nonprose_material(issue):
    record, selected = _sample()
    rows = record["merged"]["regions"]
    if issue == "protected":
        selected = (replace(selected[0], editable=False),)
    elif issue == "wrong_text":
        selected = (_p(selected[0].text + "추가 본문"),)
    elif issue == "missing":
        rows[2].pop("bbox")
    elif issue == "table":
        rows[1]["table_rows"] = [{"cells": ["1", "2"]}]
    elif issue == "vertical":
        rows[3]["reading_direction"] = "세로(우→좌)"
    elif issue == "one_column":
        for j, row in enumerate(rows):
            row["bbox"] = [100+j*35, 100, 122+j*35, 900]
    elif issue == "crossing":
        rows[3]["bbox"][1] = 175
    elif issue == "hanging":
        for row in rows[1:8:2]:
            row["bbox"][1] += 110
    elif issue == "numbered":
        record, selected = _sample([f"{i}. {t}" for i,t in enumerate(LEFT)], RIGHT)
    elif issue == "formula":
        record, selected = _sample(["2025 2024 2023 2022"]*5, RIGHT)
    else:
        selected = (replace(selected[0], text=selected[0].text[:10]),
                    replace(selected[0], text=selected[0].text[10:], section="s2"))
    assert reading_groups(record, selected) is None
