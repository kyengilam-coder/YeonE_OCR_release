"""Synthetic publishing layouts, no PDF or external design service required."""
from collections import Counter
from copy import deepcopy

import pytest

from yeone_ocr.publication_design import Design
from yeone_ocr.publication_front import classify


def _page(rows, texts=None):
    regions = [{"bbox": [y, x, y+h, r], "kind": "본문",
                "paragraphs": [{"columns": [{"text": t}]}]} for y, x, h, r, t in rows]
    return (texts or ["".join(x[-1] for x in rows)], {"merged": {"regions": regions}})


def _letters(parts):
    return Counter("".join("".join(parts).split()))


def test_title_author_publisher_and_place_remain_editable():
    rows = [(100,135,25,490,"總書"), (270,200,85,800,"山中隨筆"),
            (385,245,30,440,"杜生"), (384,475,32,635,"李氏"), (386,650,29,710,"著"),
            (440,333,24,670,"趙氏 校"), (813,360,24,642,"山河出版社"),
            (845,437,24,568,"·京·")]
    pages = {5: _page(rows)}
    before = deepcopy(pages)
    assert classify(pages, Design()) == {5: [
        ("총서", "總書"), ("책 제목", "山中隨筆"), ("표제 저자", "杜生  李氏  著"),
        ("저자", "趙氏 校"), ("발행처", "山河出版社"), ("발행지", "·京·")]}
    assert pages == before


def test_imprint_wraps_only_the_catalogue_continuation():
    page = _page([(100,180,21,520,"圖書在版編目(CIP)"),
                  (145,181,21,865,"山中隨筆, 李氏著, 趙氏校"),
                  (175,153,20,527,"訂. 五月初印."), (220,176,19,544,"ISBN 978-1"),
                  (450,320,20,390,"書號"), (451,405,18,688,"ISBN 978-1")])
    assert classify({6: page}, Design())[6] == [
        ("판권 제목", "圖書在版編目(CIP)"), ("판권", "山中隨筆, 李氏著, 趙氏校訂. 五月初印."),
        ("판권", "ISBN 978-1"), ("판권", "書號  ISBN 978-1")]


def test_credits_group_cells_in_each_printed_row_and_keep_only_first_page_start():
    rows = [(130,350,30,658,"편집 위원회"), (190,315,28,695,"기획단"),
            (264,145,23,240,"위원장"), (265,268,23,354,"김하나"),
            (311,145,23,240,"위원"), (308,370,27,449,"박셋"), (310,261,23,350,"이둘"),
            (430,320,29,675,"집필단"), (500,145,23,240,"위원"), (502,265,22,370,"류넷")]
    output = classify({7: _page(rows)}, Design())[7]
    assert output == [("명단 제목", "편집 위원회"), ("분류", "기획단"), ("명단", "위원장  김하나"),
                      ("명단", "위원  이둘  박셋"), ("분류", "집필단"), ("명단", "위원  류넷")]


def test_preface_margins_continuations_signatures_and_notes():
    preface = [(121,140,30,224,"前言"), (220,190,20,850,"今日登"),
               (237,916,56,948,"前言"), (250,140,20,850,"山。見雲"), (279,144,20,398,"色。"),
               (300,918,19,948,"二"), (321,193,20,840,"故記之①。")]
    continuation = [(128,142,20,858,"接前文。"), (180,454,17,835,"初春李生"),
                    (212,610,18,811,"二〇一三年春"), (381,46,25,83,"前"),
                    (406,47,29,86,"言"), (449,48,25,83,"三"),
                    (803,189,16,223,"①"), (801,229,19,839,"記：下"),
                    (825,141,17,460,"文。"), (847,185,19,816,"② 次句。")]
    pages = {9: _page(preface, ["前言今日登前言山. 見雲色. 二故記之①."]), 10: _page(continuation)}
    out = classify(pages, Design())
    assert out[9] == [("장제목", "前言"), ("본문", "今日登山. 見雲色."), ("본문", "故記之①."), ("쪽머리", "前言 二")]
    assert out[10] == [("계속", "接前文。"), ("서명", "初春李生"), ("날짜", "二〇一三年春"),
                       ("주석", "① 記：下文。"), ("주석", "② 次句。"), ("쪽머리", "前言 三")]
    for n in out:
        assert _letters(pages[n][0]) == _letters(t for _, t in out[n])


def test_example_and_one_based_region_hints_need_independent_visual_evidence():
    page = _page([(122,410,21,590,"일러둘점"), (164,190,20,858,"이 책은 산에 대한 "),
                  (194,140,20,855,"이야기다."), (237,424,24,596,"작은 장"),
                  (282,191,20,858,"“이야기”라고 한다.")])
    assert classify({2: page}, Design()) == {}
    guided = Design(pages={2: {"roles": {3: "장제목", 4: "분류", 5: "인용"}}},
                    examples={"일러둘점": "장제목"})
    assert classify({2: page}, guided)[2] == [("장제목", "일러둘점"), ("본문", "이 책은 산에 대한 이야기다."),
                                            ("분류", "작은 장"), ("인용", "“이야기”라고 한다.")]
    assert classify({2: page}, Design(pages={2: {"kind": "보류"}}, examples=guided.examples)) == {}


def test_back_matter_numbered_headings_are_not_long_numbered_explanations():
    page = _page([(112,140,31,310,"後記"), (225,193,21,858,"一·『小記』傳本"),
                  (259,191,20,840,"1. 細說原文, 兩者"), (299,140,20,854,"不同."),
                  (344,191,21,801,"2. 原本"), (380,190,20,858,"『小記』: “秋來.”")])
    assert classify({34: page}, Design())[34] == [
        ("장제목", "後記"), ("분류", "一·『小記』傳本"), ("본문", "1. 細說原文, 兩者不同."),
        ("분류", "2. 原本"), ("인용", "『小記』: “秋來.”")]


def test_skipped_number_must_not_be_invented_or_shift_other_region_ids():
    page = _page([(144,142,32,319,"後記"), (241,191,20,840,"前文。")])
    next_page = _page([(137,190,20,232,"4."), (172,191,20,850,"舊記所載，"),
                       (203,141,20,811,"與此不同。")], ["舊記所載, 與此不同."])
    assert classify({1: page, 2: next_page}, Design())[2] == [("본문", "舊記所載, 與此不同.")]


def test_equal_letter_sequence_with_shifted_punctuation_must_not_split_a_word():
    page = _page([(112,140,30,311,"前言"), (211,196,20,844,"山河。"),
                  (247,190,22,848,"草木。")], ["前言山河草, 木."])
    assert classify({1: page}, Design()) == {}


@pytest.mark.parametrize("reason", ["wrong-book", "wrong-page", "mixed-table", "missing", "vertical"])
def test_unsupported_or_unrelated_records_do_not_reflow(reason):
    page = _page([(140,136,35,310,"前言"), (224,182,19,833,"正文。")])
    if reason == "wrong-book":
        page[0][0] = "敘言小序。"
    elif reason == "wrong-page":
        page[1]["merged"]["pdf_page"] = 4
    elif reason == "mixed-table":
        page[1]["merged"]["regions"][0]["table_rows"] = [1]
    elif reason == "vertical":
        page[1]["merged"]["regions"][0]["reading_direction"] = "세로"
    else:
        page = (page[0], None)
    assert classify({3: page}, Design()) == {}
