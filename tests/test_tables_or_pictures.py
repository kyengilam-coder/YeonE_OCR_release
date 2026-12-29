"""A printed table becomes a table of the document only when every cell is filled; else, and for a chart, its picture goes in."""
from collections import Counter

from PIL import Image, ImageDraw, ImageFont
import pytest

from yeone_ocr import page_figures as pf, page_structure as ps, page_tables as pt

FONT = next((__import__("pathlib").Path(pf.__file__).parent / "assets" / "fonts").glob("*.otf"))
TEXT = "각 농도에서 억제 효과가 뚜렷하게 나타났고 투여량을 늘리면 수치가 낮아졌다. 대조군과 비교하여 의미 있는 차이를 보였다. "
ROWS = [["항목", "투여량", "대조군", "평균"], ["첫째 추출물", "6.81", "7.04", "3.45"], ["둘째 추출물", "0.93", "-", "4.41"],
        ["셋째 추출물", "7.84", "2.87", "5.27"], ["넷째 추출물", "2.04", "4.56", "8.65"]]


def type_(size):
    return ImageFont.truetype(str(FONT), size)


def lines(draw, y, count, at):
    out = []
    for k in range(count):
        text, x = "", 100
        while x < 880:
            char = TEXT[at % len(TEXT)]
            draw.text((x, y), char, font=type_(24), fill=0)
            x += 9 if char == " " else 24
            text, at = text + char, at + 1
        out.append(text.strip())
        y += 44
    return out, y, at


def page(middle):
    """(picture, lines over it, lines under it) with ``middle(draw, top) -> bottom`` between them."""
    image = Image.new("L", (1000, 1400), 255)
    draw = ImageDraw.Draw(image)
    over, y, at = lines(draw, 100, 5, 0)
    return image, over, lines(draw, middle(draw, y + 30) + 30, 5, at)[0]


def grid(draw, top, rows=ROWS, xs=(160, 400, 540, 680, 820), step=44):
    for i in range(len(rows) + 1):
        draw.line((xs[0], top + i * step, xs[-1], top + i * step), fill=0, width=2)
    for x in xs:
        draw.line((x, top, x, top + len(rows) * step), fill=0, width=2)
    for i, row in enumerate(rows):
        for x, right, text in zip(xs, xs[1:], row):
            if text == "-":                                 # as small as a printed dash is
                draw.rectangle(((x + right) / 2 - 4, top + i * step + 21, (x + right) / 2 + 3, top + i * step + 22), fill=0)
            else:
                draw.text(((x + right) / 2, top + i * step + step / 2), text, font=type_(20), fill=0, anchor="mm")
    return top + len(rows) * step


def axes(draw, top, left=280, wide=440, high=240):
    draw.line((left, top, left, top + high, left + wide, top + high), fill=0, width=3)
    for i in range(6):
        draw.text((left - 12, top + high - i * 44), str(20 * i), font=type_(17), fill=0, anchor="rm")
        draw.text((left + 50 + 70 * i, top + high + 16), ["0", "1", "2", "4", "8", "12"][i], font=type_(17), fill=0, anchor="mm")
    draw.text((left + wide / 2, top + high + 42), "시간(hr)", font=type_(17), fill=0, anchor="mm")
    return left, top + high


LABELS = ["0", "20", "40", "60", "80", "100", "0", "1", "2", "4", "8", "12", "시간(hr)"]


def curve(draw, top):
    left, foot = axes(draw, top)
    points = [(left + 50 + 70 * i, foot - v) for i, v in enumerate((30, 80, 150, 60, 190, 120))]
    draw.line(points, fill=0, width=3)
    for x, y in points:
        draw.ellipse((x - 6, y - 6, x + 6, y + 6), fill=0)
    return foot + 55


def bars(draw, top):
    left, foot = axes(draw, top)
    for i, v in enumerate((30, 80, 150, 60, 190, 120)):
        draw.rectangle((left + 34 + 70 * i, foot - v, left + 66 + 70 * i, foot), fill=60)
    return foot + 55


def read(image, texts, tmp_path):
    record = {"pdf_page": 1, "mode": "horizontal_zh", "image_frame": "full-page", "local_first": {"ai_page": {"used": True}},
              "merged": {"uncertain": [], "regions": [
                  {"id": f"local-line-{k}", "kind": "본문", "bbox": [0, 0, 1000, 1000], "title_text": "", "title_level": 0, "table_rows": [],
                   "paragraphs": [{"columns": [{"text": t}], "continues_from_previous": False}]} for k, t in enumerate(texts)]}}
    pf.mark([record], lambda _r: image.copy(), tmp_path)
    ps.structure_records([record], lambda _n: image.copy())
    return record


def body(record):
    return Counter("".join(c["text"] for r in record["merged"]["regions"] if not r.get("_in_figure")
                           for p in r["paragraphs"] for c in p["columns"]).replace(" ", ""))


letters = lambda texts: Counter("".join(texts).replace(" ", ""))


@pytest.mark.parametrize("by_row", (False, True))
def test_a_table_of_figures_becomes_a_table(by_row, tmp_path):
    image, over, under = page(grid)
    cells = [" ".join(row) for row in ROWS] if by_row else [text for row in ROWS for text in row]
    record = read(image, over + cells + under, tmp_path)
    [table] = record["_page_tables"].values()
    assert [[c["text"] for c in table["cells"] if c["row"] == i] for i in range(5)] == ROWS
    assert not record.get("_page_figures") and body(record) == letters(over + under)


def test_a_table_that_cannot_be_filled_goes_in_as_a_picture(tmp_path):
    image, over, under = page(grid)
    cells = [text for row in ROWS for text in row if text not in ("7.04", "5.27", "항목")]
    record = read(image, over + cells + under, tmp_path)
    assert not record.get("_page_tables")
    [figure] = record["_page_figures"]
    assert figure["box"][0] < 0.17 and figure["box"][2] > 0.81
    assert body(record) == letters(over + under) and letters(record["_figure_text"]) == letters(cells)


def test_a_dash_is_never_put_beside_the_figure_of_another_cell():
    image, over, under = page(grid)
    [(_first, _last, table)], _clear = pt.tables_of(image, over + [t for row in ROWS for t in row] + under)
    assert [c["text"] for c in table["cells"] if c["row"] == 2] == ROWS[2]
    image, over, under = page(lambda draw, top: grid(draw, top, [[t if t != "-" else "" for t in row] for row in ROWS]))
    broken = []
    pt.tables_of(image, over + [t for row in ROWS for t in row] + under, broken=broken)
    assert len(broken) == 1                              # read, but not found in print: no cell can be sure of its figure


@pytest.mark.parametrize("chart", (curve, bars))
def test_a_chart_is_a_picture_and_its_labels_leave_the_text(chart, tmp_path):
    def printed(draw, top):
        foot = chart(draw, top)
        draw.text((500, foot + 24), "그림 1. 시간에 따른 변화", font=type_(22), fill=0, anchor="mm")
        return foot + 40

    image, over, under = page(printed)
    record = read(image, over + LABELS + ["그림 1. 시간에 따른 변화"] + under, tmp_path)
    [figure] = record["_page_figures"]
    assert not record.get("_page_tables") and figure["box"][0] < 0.27 and figure["box"][2] > 0.71
    assert figure["box"][3] > 0.456                      # with the title under its axis
    assert body(record) == letters(over + ["그림 1. 시간에 따른 변화"] + under)


@pytest.mark.parametrize("step", (30, 31, 33))
def test_low_rows_with_type_as_high_as_the_cell_keep_their_columns(step):
    rows = [["구분", "처음 분획", "saponin"], ["물 추출법", "32.0", "43.1"], ["메탄올 추출법", "6.7", "70.5"]]
    image, over, under = page(lambda draw, top: grid(draw, top, rows, (160, 380, 600, 820), step))
    [(_first, _last, table)], _clear = pt.tables_of(image, over + [" ".join(row) for row in rows] + under)
    assert len(table["widths"]) == 3 and [[c["text"] for c in table["cells"] if c["row"] == i] for i in range(3)] == rows


CELLS = [text for row in ROWS for text in row]
SOME = [text for k, text in enumerate(CELLS) if k not in (5, 6)]
AXES = LABELS[:-1]


def plain_curve(draw, top):
    curve(draw, top)
    draw.rectangle((290, top + 264, 740, top + 300), fill=255)      # without the title of its axis
    return top + 262


def under_each_other(first, second, gap=60):
    return lambda draw, top: second(draw, first(draw, top) + gap)


@pytest.mark.parametrize("first, second, texts, pictures", (
    (plain_curve, grid, AXES + CELLS, 1), (grid, plain_curve, CELLS + AXES, 1),
    (grid, grid, SOME + CELLS, 1), (grid, grid, CELLS + SOME, 1), (grid, grid, CELLS * 2, 0)))
def test_a_table_beside_a_picture_stays_a_table(first, second, texts, pictures, tmp_path):
    image, over, under = page(under_each_other(first, second))
    record = read(image, over + texts + under, tmp_path)
    assert len(record.get("_page_figures") or ()) == pictures and len(record["_page_tables"]) == 2 - pictures
    assert all([c["text"] for c in t["cells"] if c["row"] == i] == ROWS[i] for t in record["_page_tables"].values() for i in range(5))
    assert body(record) == letters(over + under)


@pytest.mark.parametrize("after", (False, True))
@pytest.mark.parametrize("words", (["연구 결과"], ["3 처방 구성"], ["인삼 12g", "황기 8g", "감초 4g"]))
@pytest.mark.parametrize("labels", ([], AXES))
def test_short_lines_beside_a_chart_stay_in_the_text(words, labels, after, tmp_path):
    def middle(draw, top):
        top = plain_curve(draw, top) + 30 if after else top
        for text in words:
            draw.text((100, top), text, font=type_(24), fill=0)
            top += 44
        return top - 10 if after else plain_curve(draw, top + 20)

    image, over, under = page(middle)
    record = read(image, over + (labels + words if after else words + labels) + under, tmp_path)
    assert len(record["_page_figures"]) == 1 and body(record) == letters(over + words + under)


@pytest.mark.parametrize("count", (0, 3, 6, 10))
def test_no_sentence_leaves_with_a_table_that_was_hardly_read(count, tmp_path):
    image, over, under = page(grid)
    record = read(image, over + CELLS[:count] + under, tmp_path)
    assert not record.get("_page_tables") and len(record["_page_figures"]) == 1
    assert not letters(over + under) - body(record)


def test_a_table_read_column_by_column_is_never_set_the_wrong_way_round():
    rows = [["가군", "나군", "다군"], ["1.23", "4.56", "7.89"], ["2.34", "5.67", "8.90"], ["3.45", "6.78", "9.01"]]
    image, over, under = page(lambda draw, top: grid(draw, top, rows, (160, 380, 600, 820)))
    tables, _clear = pt.tables_of(image, over + [row[k] for k in range(3) for row in rows] + under)
    assert all([c["text"] for c in t["cells"] if c["row"] == i] == rows[i] for _a, _b, t in tables for i in range(4))
    [(_a, _b, table)], _clear = pt.tables_of(image, over + [t for row in rows for t in row] + under)
    assert [c["text"] for c in table["cells"] if c["row"] == 2] == rows[2]


def test_a_reading_left_out_and_another_repeated_leave_the_table_a_picture():
    texts = CELLS[:15] + ["5.27"] + CELLS[17:]
    image, over, under = page(grid)
    assert pt.tables_of(image, over + texts + under)[0] == []


def test_a_heading_spread_over_its_cell_is_no_reason_against_the_table():
    rows = [["항목", "수 율 %", "대조군"], ["첫째 추출물", "6.81", "7.04"], ["둘째 추출물", "0.93", "4.41"]]

    def middle(draw, top):
        foot = grid(draw, top, [[t if t != "수 율 %" else "" for t in row] for row in rows], (160, 380, 600, 820))
        for x, char in ((430, "수"), (490, "율"), (550, "%")):
            draw.text((x, top + 22), char, font=type_(20), fill=0, anchor="mm")
        return foot

    image, over, under = page(middle)
    [(_a, _b, table)], _clear = pt.tables_of(image, over + [t for row in rows for t in row] + under)
    assert [c["text"] for c in table["cells"] if c["row"] == 0] == rows[0]


def test_one_row_with_words_in_a_single_cell_is_no_table():
    """At a low resolution the strokes of a large title were taken for such a frame, and the title left the text."""
    image, over, under = page(lambda draw, top: grid(draw, top, [["卷之十一 秋心", "", ""]], (160, 400, 620, 820)))
    odd = []
    assert pt.find_tables(image, odd) == [] and odd == []
    [], _clear = pt.tables_of(image, over + ["卷之十一 秋心"] + under)


def test_a_row_lower_than_a_letter_is_no_table():
    low = page(lambda draw, top: ([draw.line((300, top + y, 540, top + y), fill=0, width=2) for y in (0, 22)],
                                  [draw.line((x, top, x, top + 22), fill=0, width=2) for x in (300, 420, 540)],
                                  [draw.line((x, top + 11, x + 60, top + 11), fill=0, width=4) for x in (330, 450)], top + 22)[-1])[0]
    assert pt.find_tables(low) == []
