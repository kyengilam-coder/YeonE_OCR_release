"""Pages in two columns: set below each other for Tesseract, with every box put back where it stands on the page."""
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageDraw

pytest.importorskip("cv2")
from ab_ocr import ocr, text_columns


def glyphs(draw, x, y, count, em=30):
    for k in range(count):
        a = x + k * (em + 3)
        draw.rectangle((a + 3, y + 3, a + em - 4, y + em - 4), outline=0, width=3)
        draw.line((a + em // 2, y + 3, a + em // 2, y + em - 4) if (k * 7 + y) % 3 else (a + 3, y + em // 2, a + em - 4, y + em // 2),
                  fill=0, width=3)


def page(columns=((150, 28), (1250, 28)), rows=34, title=True, short=(), indented=()):
    """Lines of (x, glyphs) every 60 dots from y=400 down; a title and a page number across the middle."""
    image = Image.new("L", (2400, 2800), 255)
    draw = ImageDraw.Draw(image)
    for row in range(rows):
        for side, (x, count) in enumerate(columns):
            shift = 3 if side and row in indented else 0
            glyphs(draw, x + shift * 33, 400 + row * 60, (count // 3 if row in short else count) - shift)
    if title:
        glyphs(draw, 1050, 200, 9)
        glyphs(draw, 1060, 2620, 8)
    return image


def test_two_columns_are_set_below_each_other_and_nothing_is_lost():
    image = page(short=(5, 11, 20))
    sheet, places = text_columns.stacked(image)
    assert len(places) == 4                              # title, left, right, page number
    assert places[1].x < places[2].x and places[1].y == places[2].y
    ink = lambda picture: int((np.asarray(picture.convert("L")) < 128).sum())
    assert abs(ink(sheet) - ink(image)) < 0.001 * ink(image)


def test_the_lines_of_both_columns_begin_at_one_place():
    sheet, places = text_columns.stacked(page())         # else Tesseract takes every line for a paragraph
    dark = np.asarray(sheet.convert("L")) < 128
    begins = [int(np.flatnonzero(dark[p.top:p.top + p.height].any(0))[0]) for p in places[1:3]]
    assert abs(begins[0] - begins[1]) <= 4


def test_a_box_of_the_new_picture_goes_back_to_its_place():
    image = page()
    sheet, places = text_columns.stacked(image)
    sheet, whole = np.asarray(sheet.convert("L")), np.asarray(image)
    for piece in places:
        dark = np.argwhere(sheet[piece.top:piece.top + piece.height, piece.left:piece.left + piece.width] < 128)
        (y0, x0), (y1, x1) = dark.min(0), dark.max(0) + 1
        box = [int(x0) + piece.left, int(y0) + piece.top, int(x1) + piece.left, int(y1) + piece.top]
        a, b, c, d = text_columns.on_page(box, places)
        assert np.array_equal(whole[b:d, a:c], sheet[box[1]:box[3], box[0]:box[2]])
    nested = {"words": [{"bbox": [1, 2, 3, 4], "text": "甲"}], "bbox": None}
    assert text_columns.put_back(nested, places)["words"][0]["bbox"] == [1, 2, 3, 4]     # the first piece begins at the corner


def test_the_new_picture_has_the_paper_of_the_page():
    grey = Image.eval(page(), lambda v: v * 170 // 255)
    sheet = np.asarray(text_columns.stacked(grey)[0].convert("L"))
    assert sheet.max() == 170 and (sheet == 170).mean() > 0.7


def test_a_leaning_page_keeps_its_lines_whole():
    image = page().rotate(0.8, Image.BICUBIC, fillcolor=255)
    sheet, places = text_columns.stacked(image)
    ink = lambda picture: int((np.asarray(picture.convert("L")) < 128).sum())
    assert len(places) == 4 and abs(ink(sheet) - ink(image)) < 0.002 * ink(image)


def test_a_right_column_of_many_indented_lines_is_still_a_column():
    assert len(text_columns.stacked(page(indented=set(range(34)) - {0, 7, 15, 22, 30}))[1]) == 4


def entries(columns=((150, 20), (1250, 24)), short=False):
    """Entries of three lines side by side, set apart by white or by a short last line."""
    image = Image.new("L", (2400, 2800), 255)
    draw = ImageDraw.Draw(image)
    for entry in range(9):
        for x, count in columns:
            for row in range(3):
                glyphs(draw, x, 300 + entry * (180 if short else 230) + row * 60, count // 3 if short and row == 2 else count)
    return image


def test_a_line_that_runs_into_the_gutter_does_not_break_the_columns():
    image = page(columns=((150, 28), (1180, 28)))
    glyphs(ImageDraw.Draw(image), 150 + 28 * 33, 400 + 14 * 60, 1)
    sheet, places = text_columns.stacked(image)
    assert len(places) == 4 and places[1].height > 2000


@pytest.mark.parametrize("image", (
    page(columns=((150, 60),)),                          # one column
    page(columns=((150, 6), (700, 45))),                 # names and what is said of them
    page(columns=((300, 11), (1250, 11))),               # the two halves of a verse
    entries(), entries(short=True),                      # a text beside its translation, terms and meanings
    page(rows=4),                                        # too little to tell
    Image.new("L", (2400, 2800), 255), Image.new("L", (2400, 2800), 0), Image.new("L", (1, 1), 0),
), ids=("one", "list", "verse", "apart", "short", "few", "white", "black", "dot"))
def test_other_pages_are_left_as_they_are(image):
    assert text_columns.stacked(image) is None


def test_the_columns_of_a_ruled_table_are_read_across():
    image = page()
    draw = ImageDraw.Draw(image)
    for y in range(390, 2500, 60):
        draw.line((120, y, 2220, y), fill=0, width=3)
    for x in (120, 1160, 2220):
        draw.line((x, 390, x, 2430), fill=0, width=3)
    assert text_columns.stacked(image) is None


def fake_tesseract(monkeypatch, seen, texts=(), wide=6):
    texts = list(texts)

    monkeypatch.setattr(ocr, "doctor", lambda **_: dict(available=True, executable="x", version="5", languages=["chi_tra"],
                                                        message="", tessdata_dir=None))
    monkeypatch.setattr(ocr, "_engine_metadata", lambda *_: {})

    def run(argv, **_):
        with Image.open(argv[1]) as image:
            gray = np.asarray(image.convert("L"))
            seen[:0] = [image.size, image.info.get("dpi")]
        ink = np.argwhere(gray < 128)
        y, x = ink[ink[:, 0].argmax()]                   # the lowest ink: the page number, in the last piece
        head = "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext\n"
        Path(argv[2] + ".txt").write_text((texts.pop(0) if texts else "天地玄黃宇宙洪荒日月") + "\n", encoding="utf-8")
        Path(argv[2] + ".tsv").write_text(head + f"5\t1\t1\t1\t1\t1\t{x}\t{y - 5}\t{wide}\t6\t90\t天地玄黃宇宙洪荒日月\n", encoding="utf-8")
    monkeypatch.setattr(ocr, "_run", run)


def test_the_reading_has_the_size_and_the_places_of_the_page(tmp_path, monkeypatch):
    source, seen = tmp_path / "page.png", []
    page().save(source, dpi=(300, 300))
    fake_tesseract(monkeypatch, seen)
    result = ocr.recognize_file(source, languages="chi_tra", psm=6)
    assert seen[0][1] > 2800 * 1.5 and round(seen[1][0]) == 300
    assert (result.image_width, result.image_height) == (2400, 2800)
    assert 2620 <= result.words[0]["bbox"][1] <= 2650 and 1060 <= result.words[0]["bbox"][0] <= 1324
    assert len(result.preprocessing["columns"]["pieces"]) == 4
    for psm in (3, 5):                                   # laid out by Tesseract, or vertical
        assert "columns" not in ocr.recognize_file(source, languages="chi_tra", psm=psm).preprocessing
        assert seen[0] == (2400, 2800)


def test_a_page_is_read_even_when_its_columns_cannot_be_looked_for(tmp_path, monkeypatch):
    source, seen = tmp_path / "page.png", []
    page().save(source, dpi=(300, 300))
    fake_tesseract(monkeypatch, seen)
    monkeypatch.setattr(text_columns, "stacked", lambda _image: 1 / 0)
    assert ocr.recognize_file(source, languages="chi_tra", psm=6).text and seen[0] == (2400, 2800)


def test_every_place_in_the_record_is_on_the_page(tmp_path, monkeypatch):
    source = tmp_path / "page.png"
    page().save(source, dpi=(300, 300))
    fake_tesseract(monkeypatch, [], wide=5000)           # a box past the edge of the joined picture
    result = ocr.recognize_file(source, languages="chi_tra", psm=6)
    warning, = result.preprocessing["coordinate_warnings"]
    for box in (result.words[0]["bbox"], result.words[0]["original_bbox"], warning["bbox"], warning["original_bbox"]):
        assert 2600 < box[1] < box[3] <= 2800 and box[2] <= 2400
    assert len(result.preprocessing["columns"]["placed"]) == 4


def test_a_page_that_gives_next_to_nothing_is_read_again_as_it_is(tmp_path, monkeypatch):
    source, seen = tmp_path / "page.png", []
    page().save(source, dpi=(300, 300))
    fake_tesseract(monkeypatch, seen, texts=["一", "天地玄黃宇宙洪荒日月盈昃"])
    result = ocr.recognize_file(source, languages="chi_tra", psm=6)
    assert len(result.text.strip()) == 12 and seen[0] == (2400, 2800) and "columns" not in result.preprocessing


def test_the_setting_for_two_columns_also_turns_this_off(tmp_path, monkeypatch):
    source, seen = tmp_path / "page.png", []
    page().save(source, dpi=(300, 300))
    fake_tesseract(monkeypatch, seen)
    monkeypatch.setenv("YEONE_OCR_SPLIT_COLUMNS", "0")
    ocr.recognize_file(source, languages="chi_tra", psm=6)
    assert seen[0] == (2400, 2800)
