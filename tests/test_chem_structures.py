import math
from pathlib import Path
from zipfile import ZipFile

import pymupdf
import pytest

from yeone_ocr import cli
from yeone_ocr.chem_structures import apply_to_record, classify, structure_output_records
from yeone_ocr.schema import Column, PageReading, Paragraph, Region
from yeone_ocr.state import Work

W, H = 420, 595


@pytest.mark.parametrize("text,kind", [
    ("HO", "strong"), ("OH", "strong"), ("CH₂OH", "strong"), ("HO CH3O OH", "strong"),
    ("Rha²2}- Glc-O HO", "strong"), ("OGlcH", "strong"), ("COOCH3", "strong"),
    ("OHönaringin rutin morusin", None),               # names dominate: keep the line as text
    ("0", "weak"), ("7", "weak"), ("1.", "weak"),
    ("aucubin : R=H", None), ("Menthae Herba Gentianae Scabrae Radix", None),
    ("1.生藥資料分布 86", None), ("Iridoidal glycosides geniposide, genipin", None),
    ("생약은 CH3OH 로 추출한다", None), ("", None),
])
def test_line_classification(text, kind):
    assert classify(text) == kind


def _norm(x0, y0, x1, y1):
    return [round(y0 * 1000 / H), round(x0 * 1000 / W), round(y1 * 1000 / H), round(x1 * 1000 / W)]


def _line(index, text, box):
    return Region(id=f"local-line-{index}", kind="본문", bbox=_norm(*box), reading_direction="가로",
                  paragraphs=[Paragraph(columns=[Column(col_from_right=1, text=text)])]).model_dump()


def _page(doc):
    """Body text, a ring structure with atom labels, its name, more body text."""
    page = doc.new_page(width=W, height=H)
    page.insert_text((40, 60), "Body text before the structure", fontsize=10)
    cx, cy, r = 150, 200, 30
    points = [(cx + r * math.cos(math.radians(30 + 60 * k)), cy + r * math.sin(math.radians(30 + 60 * k))) for k in range(7)]
    for a, b in zip(points, points[1:]):
        page.draw_line(a, b, width=1.2)
    page.draw_line(points[0], (cx + 60, cy - 20), width=1.2)          # bond out to the OH label
    page.insert_text((cx + 62, cy - 18), "OH", fontsize=10)
    page.draw_line(points[3], (cx - 60, cy + 20), width=1.2)
    page.insert_text((cx - 76, cy + 28), "HO", fontsize=10)
    page.draw_line(points[1], (cx, cy + 45), width=1.2)               # bond down to CH2OH
    page.insert_text((cx - 10, cy + 55), "CH2OH", fontsize=10)
    page.insert_text((cx - 20, cy + 80), "aucubin : R=H", fontsize=10)
    page.insert_text((40, 330), "Body text after the structure", fontsize=10)
    regions = [_line(1, "Body text before the structure", (40, 51, 200, 62)),
               _line(2, "OH", (cx + 62, cy - 27, cx + 76, cy - 16)),
               _line(3, "HO", (cx - 76, cy + 19, cx - 62, cy + 30)),
               _line(4, "CH2OH", (cx - 10, cy + 46, cx + 22, cy + 57)),
               _line(5, "aucubin : R=H", (cx - 20, cy + 71, cx + 50, cy + 82)),
               _line(6, "Body text after the structure", (40, 321, 200, 332))]
    return regions


def _record(regions):
    return {"pdf_page": 1, "mode": "horizontal_zh", "image_frame": "full-page", "file": "source.pdf",
            "merged": PageReading(pdf_page=1).model_dump() | {"regions": regions},
            "local_grades": [{"region_id": "local-line-2", "start": 0, "end": 2, "kind": "red"},
                             {"region_id": "local-line-6", "start": 0, "end": 4, "kind": "blue"}],
            "crops": {}}


def test_structure_lines_become_one_figure_and_names_stay_text():
    with pymupdf.open() as doc:
        record = _record(_page(doc))
        out = structure_output_records([record], doc, log=lambda _: None)[0]
    kinds = [(r["id"], r["kind"]) for r in out["merged"]["regions"]]
    assert kinds == [("local-line-1", "본문"), ("chem-1", "도식"), ("local-line-5", "본문"), ("local-line-6", "본문")]
    top, left, bottom, right = out["merged"]["regions"][1]["bbox"]
    # The ring (ink, not a label) is inside the picture; the compound name below it is not.
    assert top * H / 1000 <= 172 and bottom * H / 1000 <= 271 + .5 and bottom * H / 1000 >= 255
    assert left * W / 1000 <= 75 and right * W / 1000 >= 225
    assert [g["region_id"] for g in out["local_grades"]] == ["local-line-6"]
    assert record["merged"]["regions"][1]["kind"] == "본문"                       # the input record is untouched


def test_a_lone_formula_in_body_text_and_vertical_pages_are_left_alone():
    regions = [_line(1, "Body text", (40, 51, 200, 62)), _line(2, "CH3OH", (40, 70, 80, 81)),
               _line(3, "Body text", (40, 90, 200, 101))]
    record = _record(regions)
    assert apply_to_record(record, W, H)[1] == 0
    with pymupdf.open() as doc:
        vertical = _record(_page(doc)) | {"mode": "vertical"}
        assert structure_output_records([vertical], doc, log=lambda _: None)[0] is vertical


def test_existing_figure_regions_are_not_doubled():
    with pymupdf.open() as doc:
        regions = _page(doc)
        figure = Region(id="fig", kind="도식", bbox=_norm(60, 160, 240, 265)).model_dump()
        out = structure_output_records([_record([figure, *regions])], doc, log=lambda _: None)[0]
    assert [r["kind"] for r in out["merged"]["regions"]].count("도식") == 1


def test_editable_hwpx_puts_the_structure_in_as_a_picture(tmp_path):
    pdf = tmp_path / "source.pdf"
    with pymupdf.open() as doc:
        regions = _page(doc)
        doc.save(pdf)
    work = Work(str(pdf), str(tmp_path / "work"))
    work.save_record(1, _record(regions))
    args = cli.build_parser().parse_args(["build", str(pdf), "--work", str(work.dir), "--reader", "mock",
                                          "--no-context", "--no-highlight", "--out", "chem"])
    with pymupdf.open(pdf) as doc:
        assert cli.cmd_build(args, work, doc) == 0
    with ZipFile(work.out_dir / "chem.hwpx") as z:
        body = "".join(z.read(n).decode("utf-8") for n in z.namelist() if n.startswith("Contents/section"))
        assert any(n.startswith("BinData/") for n in z.namelist())
    assert "Body text before the structure" in body and "aucubin" in body
    assert "CH2OH" not in body and ">HO<" not in body and ">OH<" not in body
    assert Path(work.record_path(1)).read_text(encoding="utf-8").count("CH2OH") == 1   # the reading keeps its text


def test_source_layout_hwpx_shows_the_structure_as_a_picture(tmp_path):
    import re
    pdf = tmp_path / "source.pdf"
    with pymupdf.open() as doc:
        regions = _page(doc)
        pix = doc[0].get_pixmap(dpi=200)
        with pymupdf.open() as scan:                       # a scanned page: the structure exists only as pixels
            page = scan.new_page(width=W, height=H)
            page.insert_image(page.rect, pixmap=pix)
            scan.save(pdf)
    work = Work(str(pdf), str(tmp_path / "work"))
    work.save_record(1, _record(regions))
    texts = {}
    for flags in ((), ("--no-chem-structures",)):
        name = "off" if flags else "on"
        args = cli.build_parser().parse_args(["build", str(pdf), "--work", str(work.dir), "--reader", "mock", "--no-context",
                                              "--layout", "source", "--out", name, *flags])
        with pymupdf.open(pdf) as doc:
            assert cli.cmd_build(args, work, doc) == 0
        with ZipFile(work.out_dir / f"{name}.hwpx") as z:
            body = z.read("Contents/section0.xml").decode("utf-8")
        texts[name] = (re.findall(r"<hp:t>([^<]*)", body), body.count("<hp:pic"))
    assert texts["on"] == (["Body text before the structure", "aucubin : R=H", "Body text after the structure"], 1)
    assert "OH" in texts["off"][0] and texts["off"][1] == 0
