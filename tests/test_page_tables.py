"""Printed tables found on a drawn page and written as native HWPX tables (no model, no engine)."""
import zipfile
import re

from PIL import Image, ImageDraw

from yeone_ocr import page_structure as ps, page_tables as pt
from yeone_ocr.blocks import Block
from yeone_ocr.hwpx_writer import BasicLook, write_hwpx
from yeone_ocr.presets import resolve_preset

EM = 24
XS, YS = [100, 260, 560, 900], [300, 360, 440, 520]
GRID = [["藥名", "性味歸經", "主治功效"], ["人參", "甘微寒", "補五臟安精神"], ["黃連", "苦寒", "熱氣目痛"]]


def write(draw, x, y, text):
    for k, char in enumerate(text):
        if char != " ":
            left = x + k * EM
            draw.rectangle((left + 2, y + 1, left + EM - 3, y + EM - 2), outline=0, width=3)
            draw.line((left + 4, y + 12, left + EM - 5, y + 12), fill=0, width=3)


def table(grid=GRID, *, upright=True, level=None, skip=(), above="主補五臟安精神定魂魄止驚悸除邪氣明目開心益智"):
    image = Image.new("L", (1000, 1000), 255)
    draw = ImageDraw.Draw(image)
    for row in range(3):
        write(draw, 100, 100 + 48 * row, above)
        write(draw, 100, 640 + 48 * row, above)
    for i, y in enumerate(YS):
        if level is None or i in level:
            draw.line((XS[0], y, XS[-1], y), fill=0, width=3)
    for j, x in enumerate(XS):
        if upright:
            for i in range(3):
                if (i, j) not in skip:
                    draw.line((x, YS[i], x, YS[i + 1]), fill=0, width=3)
    texts = [above] * 3
    for i, row in enumerate(grid):
        for j, text in enumerate(row):
            if text:
                write(draw, XS[j] + 14, (YS[i] + YS[i + 1]) // 2 - 12, text)
                texts.append(text)
    return image, texts + [above] * 3


def cells(spec):
    return {(c["row"], c["column"]): c["text"] for c in spec["cells"]}


WANT = {(i, j): GRID[i][j] for i in range(3) for j in range(3)}


def test_a_ruled_table_takes_the_readings_between_the_text_around_it():
    image, texts = table()
    [(first, last, spec)], clear = pt.tables_of(image, texts)
    assert (first, last) == (3, 12) and cells(spec) == WANT
    assert clear.convert("L").crop((90, 290, 910, 530)).getextrema()[0] > 200


def test_rows_read_as_single_lines_are_divided_among_the_cells():
    image, texts = table()
    rows = texts[:3] + [" ".join(r) for r in GRID] + texts[-3:]
    [(first, last, spec)], _clear = pt.tables_of(image, rows)
    assert (first, last) == (3, 6) and cells(spec) == WANT


def test_a_missing_rule_makes_one_merged_cell():
    grid = [["藥名", "性味歸經主治功效", ""], *GRID[1:]]
    image, texts = table(grid, skip={(0, 2)})
    [(_a, _b, spec)], _clear = pt.tables_of(image, texts)
    top = next(c for c in spec["cells"] if (c["row"], c["column"]) == (0, 1))
    assert top["columns"] == 2 and top["text"] == "性味歸經主治功效" and len(spec["cells"]) == 8


def test_a_slightly_turned_page_still_gives_its_table():
    image, texts = table()
    [(_a, _b, spec)], _clear = pt.tables_of(image.rotate(1, fillcolor=255, resample=Image.BICUBIC), texts)
    assert cells(spec) == WANT


def test_three_level_rules_make_a_table_without_upright_ones():
    image, texts = table(upright=False, level={0, 1, 3})
    [(_a, _b, spec)], _clear = pt.tables_of(image, texts)
    assert cells(spec) == WANT


def test_running_text_and_readings_that_do_not_fit_make_no_table():
    image, texts = table(upright=False, level=())
    assert pt.tables_of(image, texts)[0] == []
    image, texts = table()
    assert pt.tables_of(image, texts[:3] + ["天地玄黃宇宙洪荒日月盈昃" * 9] + texts[-3:])[0] == []


def test_the_record_keeps_every_letter_around_its_table():
    image, texts = table()
    source = {"pdf_page": 1, "mode": "horizontal_zh", "local_first": {"ai_page": {"used": True}}, "merged": {"uncertain": [], "regions": [
        {"id": f"local-line-{i}", "kind": "본문", "bbox": [0, 0, 1000, 1000], "title_text": "", "title_level": 0, "table_rows": [],
         "paragraphs": [{"columns": [{"text": t}], "continues_from_previous": False}]} for i, t in enumerate(texts)]}}
    ps.structure_records([source], lambda _n: image)
    out = source
    letters = "".join(c["text"] for r in out["merged"]["regions"] for p in r["paragraphs"] for c in p["columns"])
    letters += "".join(c for r in out["merged"]["regions"] for row in r["table_rows"] for c in row["cells"])
    assert sorted(letters.replace("\n", "")) == sorted("".join(texts))
    assert sum(bool(r["table_rows"]) for r in out["merged"]["regions"]) == 1


def section(path):
    with zipfile.ZipFile(path) as z:
        return z.read("Contents/section0.xml").decode()


def test_the_table_is_written_with_its_merged_and_repeating_cells(tmp_path):
    grid = [["藥名", "性味歸經主治功效", ""], *GRID[1:]]
    image, texts = table(grid, skip={(0, 2)})
    [(_a, _b, spec)], _clear = pt.tables_of(image, texts)
    rows = [["" for _ in range(3)] for _ in range(3)]
    for c in spec["cells"]:
        rows[c["row"]][c["column"]] = c["text"]
    path = tmp_path / "table.hwpx"
    stats = write_hwpx([Block("table", rows=rows, layout={"table": spec})], str(path), BasicLook(resolve_preset("basic")))
    xml = section(path)
    assert stats["tables"] == 1 and not stats["validate_issues"]
    assert xml.count("<hp:tbl ") == 1 and xml.count("<hp:tc ") == 8 and 'colSpan="2"' in xml
    assert re.sub("<[^>]+>", "", xml).count("性味歸經主治功效") == 1


def test_a_control_character_never_stops_the_file(tmp_path):
    path = tmp_path / "control.hwpx"
    write_hwpx([Block("para", text="人參\x00甘草")], str(path), BasicLook(resolve_preset("basic")))
    assert "人參 甘草" in re.sub("<[^>]+>", "", section(path))


def test_photographs_on_a_page_are_not_taken_for_its_lines():
    image, texts = table()
    draw = ImageDraw.Draw(image)
    for left in (100, 540):
        for y in range(800, 950):                        # a photograph: many tones, no text
            draw.line((left, y, left + 330, y), fill=90 + (y * 7) % 90)
    out = ps._photoless(image).convert("L")
    assert out.crop((95, 795, 875, 955)).getextrema()[0] > 200
    assert out.crop((0, 0, 1000, 780)).tobytes() == image.crop((0, 0, 1000, 780)).tobytes()


def test_a_tinted_box_around_text_stays():
    image = Image.new("L", (1000, 1000), 255)
    draw = ImageDraw.Draw(image)
    draw.rectangle((200, 300, 800, 700), fill=210)
    write(draw, 260, 480, "人參甘草黃連")
    assert ps._photoless(image) is image


def test_a_cell_whose_print_is_not_found_never_shifts_the_others():
    grid = [[a * 2 for a in row] for row in ("甲乙丙", "丁戊己", "庚辛壬")]
    for hidden in ((0, 0), (1, 1), (2, 2)):
        image, texts = table(grid)
        i, j = hidden
        ImageDraw.Draw(image).rectangle((XS[j] + 10, YS[i] + 8, XS[j + 1] - 10, YS[i + 1] - 8), fill=255)
        assert pt.tables_of(image, texts)[0] == []


def test_rules_around_running_text_make_no_table_and_the_text_keeps_its_paragraphs():
    image = Image.new("L", (1000, 1400), 255)
    draw = ImageDraw.Draw(image)
    draw.rectangle((70, 80, 930, 1320), outline=0, width=3)
    draw.line((70, 140, 930, 140), fill=0, width=3)
    texts, y = ["本草綱目"], 180
    write(draw, 120, 98, texts[0])
    for _paragraph in range(4):
        for k in range(5):
            text = (("主補五臟安精神定魂魄止驚悸除邪氣明目" * 2)[k:k + (30 if k == 0 else 32 if k < 4 else 12)])
            write(draw, 100 + (48 if k == 0 else 0), y, text)
            texts.append(text + ("。" if k == 4 else ""))
            y += 46
    assert pt.tables_of(image, texts)[0] == []
    lines = {1: ps._measured({"pdf_page": 1, "mode": "horizontal_zh"}, list(enumerate(texts)), lambda _n: image, None)[0]}
    assert sum(g.role == "본문" for g in ps.plan(lines)[1][2]) == 4


def test_a_dark_heading_row_is_read_as_light_type():
    image, texts = table()
    draw = ImageDraw.Draw(image)
    top = image.crop((XS[0] + 3, YS[0] + 3, XS[-1] - 3, YS[1] - 3))
    image.paste(top.point(lambda v: 60 if v > 128 else 255), (XS[0] + 3, YS[0] + 3))
    for x in XS:
        draw.line((x, YS[0], x, YS[1]), fill=0, width=3)
    [(_a, _b, spec)], _clear = pt.tables_of(image, texts)
    assert cells(spec) == WANT and spec["cells"][0]["fill"] == "#D9D9D9"


def test_text_packed_into_a_tinted_box_is_no_photograph():
    image = Image.new("L", (1000, 1400), 255)
    draw = ImageDraw.Draw(image)
    draw.rectangle((150, 300, 850, 900), fill=200)
    for k in range(16):
        write(draw, 180, 330 + 34 * k, "主補五臟安精神定魂魄止驚悸除邪氣明目開心益智")
    assert ps._photoless(image) is image


def test_a_native_table_that_fails_still_leaves_its_text(tmp_path, monkeypatch):
    from yeone_ocr import table_hwpx
    monkeypatch.setattr(table_hwpx.Tables, "add", lambda *_a: 1 / 0)
    path = tmp_path / "plain.hwpx"
    write_hwpx([Block("table", rows=[["人參", "甘草"]], layout={"table": {"cells": []}})], str(path), BasicLook(resolve_preset("basic")))
    assert "甘草" in section(path)
