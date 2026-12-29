import pymupdf
from PIL import Image, ImageDraw

from yeone_ocr.mixed_line_recheck import MEASURED_LINE, PRESERVED_TABLE_LINE, _accept, _refine_page, grid_boxes
from yeone_ocr.schema import PageReading
from yeone_ocr.textlayer import own_text, searchable_pdf


def _region(identity, box, text):
    return {
        "id": identity, "kind": "본문", "bbox": box,
        "paragraphs": [{"columns": [{"col_from_right": 1, "text": text}]}],
    }


def test_refines_body_without_reinterpreting_table_or_mutating_input(monkeypatch):
    page_image = Image.new("L", (600, 800), 255)
    draw = ImageDraw.Draw(page_image)
    for x in (70, 210, 350, 530):
        draw.line((x, 320, x, 480), fill=0, width=2)
    for y in (320, 400, 480):
        draw.line((70, y, 530, y), fill=0, width=2)
    body_box, cell_box = [100, 100, 120, 770], [435, 150, 455, 320]
    old_body = _region("body", body_box, "사람의 대인괴계가 좋다")
    cell = _region("table", cell_box, "표 안의 글자")
    record = {"merged": {"regions": [old_body, cell]}}
    monkeypatch.setattr("yeone_ocr.mixed_line_recheck._source_rows", lambda page: [
        ("사람의 대인괴계가 좋다.", body_box, {}), ("표 안의 글자", cell_box, {}),
    ])

    def recognize(language, boxes):
        assert language == "kor" and len(boxes) == 1
        return [{"text": "사람의 대인관계가 좋다", "score": .95}]

    with pymupdf.open() as document:
        result, count = _refine_page(record, document.new_page(), page_image, recognize, str)
    assert count == 1 and len(grid_boxes(page_image)) == 1
    body, protected_cell = result["merged"]["regions"]
    assert body["note"] == MEASURED_LINE
    assert body["paragraphs"][0]["columns"][0]["text"] == "사람의 대인관계가 좋다."
    assert protected_cell == {**cell, "note": PRESERVED_TABLE_LINE}
    assert record["merged"]["regions"][0] == old_body


def test_hanja_requires_high_confidence_and_preserves_parenthetical_text():
    seed = "(1) 화국(￥n局)"
    fresh = "(1) 화국()"
    assert _accept(seed, fresh, .91, [], {1: ("和局", .94)}, str) == "(1) 화국(和局)"
    assert _accept(seed, fresh, .91, [], {1: ("和局", .60)}, str) == seed
    assert _accept("대인관계(人際關係)를 살핀다.", "대인관계를 살핀다.", .91, [], {}, str) is None


def test_verified_gloss_disambiguates_one_similar_initial(monkeypatch):
    monkeypatch.setattr("yeone_ocr.collate.reading.char_readings",
                        lambda c: {"八": ("팔",), "卦": ("괘",)}[c])
    assert _accept("팔패(八환) 등을 본다.", "팔쾌() 등을 본다.", .94,
                   [], {0: ("八卦", .97)}, str) == "팔괘(八卦) 등을 본다."


def test_table_digits_and_korean_spaces_survive_pdf_roundtrip(tmp_path, monkeypatch):
    image = Image.new("L", (420, 600), 255)
    monkeypatch.setattr("yeone_ocr.mixed_line_recheck.grid_boxes", lambda _: [[100, 100, 450, 900]])
    cells = [
        {**_region("ten", [150, 560, 171, 605], "10"), "note": "기존 검수 메모"},
        _region("eleven", [150, 616, 171, 659], "11"),
        _region("twelve", [150, 672, 171, 717], "12"),
        {"id": "table", "kind": "단순표", "bbox": [300, 160, 400, 725],
         "table_rows": [{"cells": ["한글 값", "漢字 値"]}]},
    ]
    original = {"merged": {"pdf_page": 1, "regions": cells}}
    path = tmp_path / "table.pdf"
    with pymupdf.open() as document:
        page = document.new_page(width=420, height=600)
        prepared, _ = _refine_page(original, page, image, None, str)
        reading = PageReading.model_validate(prepared["merged"])
        searchable_pdf(document, [1], lambda _: (reading, image, (0, 0, 420, 600), False), path)
    assert original["merged"]["regions"][0]["note"] == "기존 검수 메모"
    with pymupdf.open(path) as document:
        words = " ".join(own_text(document, 1))
        for text in ("10", "11", "12", "한글 값", "漢字 値"):
            assert text in words and document[0].search_for(text)


def test_a_word_of_dense_type_is_not_a_table():
    import pymupdf
    from yeone_ocr.source_layout_hwpx import FONT_FILE
    with pymupdf.open() as doc:
        page = doc.new_page(width=420, height=595)
        for k in range(12):
            page.insert_text((40, 60 + k * 20), "따뜻하다 뒷사람을 章藥의 書書의 골짜기를", fontsize=14, fontname="k", fontfile=str(FONT_FILE))
        page.draw_rect((40, 400, 340, 420), width=1)
        page.draw_line((140, 400), (140, 420), width=1)
        page.draw_line((240, 400), (240, 420), width=1)
        pix = page.get_pixmap(dpi=150, colorspace=pymupdf.csGRAY)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    boxes = grid_boxes(image)
    assert len(boxes) == 1 and 650 < boxes[0][0] < 700          # the ruled row alone
