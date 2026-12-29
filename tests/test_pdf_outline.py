"""The searchable PDF always has bookmarks."""
import json

import pymupdf

from test_page_figures import book
from yeone_ocr import cli, pdf_outline


def searchable(source, work, out):
    assert cli.main(["textlayer", str(source), "--work", str(work), "--dpi", "150", "--out", str(out)]) == 0
    with pymupdf.open(out) as pdf:
        return pdf.get_toc(), pdf.pagemode


def test_a_book_without_headings_gets_its_pages(tmp_path):
    source, work, _read = book(tmp_path, True)
    toc, mode = searchable(source, work, tmp_path / "out.pdf")
    assert toc == [[1, f"{n}쪽", n] for n in range(1, 6)] and mode == "UseOutlines"


def test_headings_of_the_reading_become_bookmarks(tmp_path):
    source, work, _read = book(tmp_path, True)
    for n, title in ((1, "第一章 산의 모양"), (5, "第二章 바람")):
        path = work / "readings" / f"p{n:03d}.json"
        record = json.loads(path.read_text(encoding="utf-8"))
        first = record["merged"]["regions"][0]
        first["paragraphs"][0]["columns"][0]["text"] = title
        first["bbox"][0], first["bbox"][2] = 330, 520
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    toc, _mode = searchable(source, work, tmp_path / "out.pdf")
    assert [(t, p) for _l, t, p in toc] == [("第一章 산의 모양", 1), ("第二章 바람", 5)]


def test_the_original_bookmarks_stay_and_broken_ones_do_not(tmp_path):
    source, work, _read = book(tmp_path, True)
    pdf = pymupdf.open(source)
    pdf.set_toc([[1, "머리말", 1], [2, "산", 2], [1, "물", 4]])
    pages = lambda: [json.loads(p.read_text(encoding="utf-8")) for p in sorted((work / "readings").glob("*.json"))]
    assert pdf_outline.make(pages(), pdf, work, None) == ([[1, "머리말", 1], [2, "산", 2], [1, "물", 4]], "원본")
    pdf.set_toc([[1, "목차", -1]])
    assert pdf_outline.make(pages(), pdf, work, None)[1] == "쪽"


def test_levels_never_jump_and_repeats_are_dropped():
    heads = {1: [[6, "가"]], 2: [[3, "제1장"], [6, "나"]], 3: [[3, "제1장"], [5, "다"]], 9: [[3, "제1장"]]}
    rows = pdf_outline.entries(heads, 10)
    assert rows == [[1, "가", 1], [1, "제1장", 2], [2, "나", 2], [2, "다", 3], [1, "제1장", 9]]
    pymupdf_doc = pymupdf.open()
    for _ in range(10):
        pymupdf_doc.new_page()
    pymupdf_doc.set_toc(rows)


def test_contents_pages_get_one_bookmark():
    assert [r[1:] for r in pdf_outline.entries({3: [[3, "目 錄"]], 4: [[3, "차례"]], 5: [[3, "차례"]], 9: [[3, "제1장"]]}, 20)] == [["目 錄", 3], ["제1장", 9]]


def test_a_long_book_with_few_headings_keeps_its_pages_too():
    rows = pdf_outline.entries({40: [[3, "제1장"]]}, 400)
    assert rows[0] == [1, "제1장", 40] and rows[1] == [1, "쪽 바로 가기", 1] and rows[2] == [2, "1–10쪽", 1] and len(rows) == 42


def test_noise_is_no_title():
    assert pdf_outline._title("| ~ 2 ^") == "" and pdf_outline._title("12") == "" and pdf_outline._title("■ 凡例") == "凡例"
    assert len(pdf_outline._title("산" * 200)) == 60
