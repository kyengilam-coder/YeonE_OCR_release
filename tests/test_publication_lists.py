"""Publication mode only restores boundaries that the source material supports."""
from collections import Counter

from yeone_ocr.publication_lists import classify


def _region(text, y, x=130, end=450):
    return {"paragraphs": [{"columns": [{"text": text}]}], "bbox": [y, x, y + 20, end]}


def _page(regions, text=None):
    if text is None:
        text = "".join(r["paragraphs"][0]["columns"][0]["text"] for r in regions)
    return [text], {"merged": {"regions": regions}}


def _letters(values):
    return Counter("".join("".join(values).split()))


def test_merged_contents_uses_column_order_and_preserves_all_printed_glyphs():
    regions = [
        _region("目录", 90), _region("卷之一", 150),
        _region("芍药", 150, 540, 620), _region("四七", 150, 810, 870),
        _region("药性……", 180), _region("牡丹皮……四八", 181, 540, 870),
        _region("本草发明", 190, 42, 65),
        _region("人参", 210, 140, 210), _region("三七", 212, 385, 460),
        _region("二", 218, 42, 69), _region("羌活……四九", 210, 540, 870),
        _region("白术…三八", 240),
    ]
    before = "目錄卷之一芍藥四七藥性 … 牡丹皮 … 四八本草發明人蔘三七二羌活 … 四九白朮 … 三八"
    groups = classify({19: _page(regions, before)})[19]
    assert groups == [
        ("차례 제목", "目錄"), ("쪽머리", "本草發明 二"), ("차례 상위", "卷之一"),
        ("차례 항목", "藥性 …"), ("차례 항목", "人蔘\t三七"), ("차례 항목", "白朮 …\t三八"),
        ("오른쪽 차례 항목", "芍藥\t四七"), ("차례 항목", "牡丹皮 …\t四八"),
        ("차례 항목", "羌活 …\t四九"),
    ]
    assert _letters([before]) == _letters(t for _, t in groups)


def test_book_catalogue_has_no_guessed_references_and_joins_split_headings():
    cells = [
        _region("醫", 150, 199, 245), _region("經", 151, 270, 303),
        _region("脈義簡摩", 150, 499, 580),
        _region("內經博議", 180), _region("傷寒考", 180, 499, 620),
        _region("內經精要", 210), _region("傷寒大白", 210, 500, 620),
        _region("醫經津渡", 240), _region("傷寒分經", 240, 501, 620),
        _region("IV", 938, 479, 508),
    ]
    pages = {7: _page([_region("總書目", 80)] + cells), 8: _page(cells), 10: _page(cells)}
    lists = classify(pages)
    assert set(lists) == {7, 8}
    assert lists[7] == [("서목 제목", "總書目")] + lists[8]
    assert lists[8][:2] == [("쪽머리", "IV"), ("서목 분류", "醫經")]
    assert lists[8][5] == ("오른쪽 서목 항목", "脈義簡摩")
    assert _letters(pages[8][0]) == _letters(t for _, t in lists[8])


def test_wrapped_label_is_joined_only_with_its_own_continuation():
    cells = [_region("目錄", 65), _region("治病有中外先后之法此三因之", 140),
             _region("法也", 170, 157, 210), _region("…一三", 171, 310, 460),
             _region("論藥必本四時…一三", 200), _region("制方之法…一五", 230)]
    assert classify({3: _page(cells)})[3][1:] == [
        ("차례 항목", "治病有中外先后之法此三因之法也…\t一三"),
        ("차례 항목", "論藥必本四時…\t一三"), ("차례 항목", "制方之法…\t一五")]


def test_real_tabs_keep_index_ranges_and_punctuation_without_geometry():
    pages = {12: (["찾아보기", "ㄱ", "갈근 12, 20–21", "감초 … 3", "ㄴ", "녹용 (56)"], None)}
    assert classify(pages)[12] == [
        ("색인 제목", "찾아보기"), ("색인 표제", "ㄱ"), ("색인 항목", "갈근\t12, 20–21"),
        ("색인 항목", "감초 …\t3"), ("색인 표제", "ㄴ"), ("색인 항목", "녹용\t(56)")]


def test_ambiguous_or_unrelated_records_do_not_reassign_references():
    cells = [_region("目錄", 50), _region("甲…一", 180), _region("乙…二", 210)]
    assert not classify({5: _page(cells, "目錄甲…二乙…一")})
    assert not classify({5: _page(cells, "目錄甲…一乙…")})
    assert not classify({5: _page(cells[1:])})
    assert not classify({5: (["목차", "목차 다음에는 본문이 나옵니다."], None)})


def test_only_outdented_category_labels_head_a_section():
    cells = [_region("目錄", 40), _region("草部上 … 三七", 80, 125),
             _region("人蔘…三七", 110, 150), _region("百部…九〇", 140, 151),
             _region("白朮…三八", 170, 151), _region("三九", 200, 370)]
    result = classify({3: _page(cells)})[3]
    assert result[1] == ("차례 상위", "草部上 …\t三七")
    assert result[3] == ("차례 항목", "百部…\t九〇")
    assert result[-1] == ("차례 항목", "三九")


def test_wrong_page_or_structured_table_is_left_in_place():
    cells = [_region("Index", 50), _region("Anise … 8", 80), _region("Tea … 12", 110)]
    texts, record = _page(cells)
    assert not classify({4: (texts, dict(record, pdf_page=5))})
    cells[1]["kind"] = "단순표"
    assert not classify({4: (texts, record)})


def test_numeric_label_and_split_right_edge_folio_stay_distinct():
    cells = [_region("索引", 50), _region("三七", 100), _region("二", 100, 901, 917),
             _region("五", 100, 918, 937), _region("人蔘", 145), _region("八", 145, 911, 947)]
    assert classify({1: _page(cells)})[1][1:] == [
        ("색인 항목", "三七\t二五"), ("색인 항목", "人蔘\t八")]


def test_partial_folio_after_leader_is_not_absorbed_into_the_label():
    cells = [_region("目錄", 40), _region("鶴蝨 … 四", 100),
             _region("—", 130, 356, 400), _region("四", 130, 420, 449),
             _region("白鮮 … 一", 160, 130, 428), _region("五", 160, 421, 449)]
    assert classify({9: _page(cells)})[9][1:] == [
        ("차례 항목", "鶴蝨 …\t四"), ("차례 항목", "—四"), ("차례 항목", "白鮮 …\t一五")]
