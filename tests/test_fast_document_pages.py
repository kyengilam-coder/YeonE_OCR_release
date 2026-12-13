from itertools import groupby

from hwpx import HwpxDocument
from lxml import etree

from yeone_ocr.ai_document_edit import HP
from yeone_ocr.ai_document_pages import _fast_pages, read_hwpx_pages
from yeone_ocr.source_lists import _columns, _restore_columns


def test_fast_pages_keep_hard_breaks_and_slice_continuations_once(tmp_path):
    source = tmp_path / "long.hwpx"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("표지")
        body = doc.add_paragraph("甲乙丙丁, 한글 123. \U00020000" * 4000)
        body.element.set("pageBreak", "1")
        for i in range(15):
            doc.add_paragraph(f"{i}. 漢字 문단")
        doc.save_to_path(source)

    index = read_hwpx_pages(source)
    assert index.mode == "빠른 쪽 배치 추정"
    assert len(index.pages) > 10 and all(index.pages)
    assert "".join(r.text for r in index.pages[0]) == "표지"
    assert index.pages[1][0].text.startswith("甲乙丙丁")
    assert index.pages[1][0].paragraph == index.pages[2][0].paragraph
    rows = (row for page in index.pages for row in page)
    assert [(n, "".join(r.text for r in group)) for n, group in groupby(rows, key=lambda r: r.paragraph)] == [
        (p.id, p.text) for p in index.document.paragraphs
    ]

    root = next(iter(index.document.archive.roots.values()))
    columns = etree.SubElement(root, HP + "colPr", colCount="2")
    assert _fast_pages(index.document) is None
    root.remove(columns)
    for _, node in index.document.archive.locations:
        etree.SubElement(node, HP + "linesegarray")
    assert _fast_pages(index.document) is None


def test_fast_native_contents_pages_preserve_both_columns_and_resume_body(tmp_path):
    source = tmp_path / "contents.hwpx"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("표지")
        for i in (1, 2):
            left = doc.add_paragraph(f"왼쪽 {i}").element
            left.set("pageBreak", "1")
            _columns(left, 2, gap=1800)
            etree.SubElement(next(left.iter(HP + "colPr")), HP + "colLine",
                             type="SOLID", width="0.12 mm", color="#666666")
            for _ in range(12):
                doc.add_paragraph("漢字 목록")
            right = doc.add_paragraph(f"오른쪽 {i}").element
            right.set("columnBreak", "1")
            doc.add_paragraph("다음 항목")
        _restore_columns(doc.add_paragraph("한 단으로 복귀").element, None)
        body = doc.add_paragraph("원문과 한자 漢字" * 6500).element
        body.set("pageBreak", "1")
        doc.save_to_path(source)

    index = read_hwpx_pages(source)
    assert index.mode == "빠른 쪽 배치 추정"
    for i in (1, 2):
        assert [r.text for r in index.pages[i][:15]] == [
            f"왼쪽 {i}", *(["漢字 목록"] * 12), f"오른쪽 {i}", "다음 항목"]
    assert index.pages[2][-1].text == "한 단으로 복귀"
    assert index.pages[3][0].text.startswith("원문과 한자")
    rows = (row for page in index.pages for row in page)
    assert [(n, "".join(r.text for r in group)) for n, group in groupby(rows, key=lambda r: r.paragraph)] == [
        (p.id, p.text) for p in index.document.paragraphs
    ]

    root = next(iter(index.document.archive.roots.values()))
    two = next(c for c in root.iter(HP + "colPr") if c.get("colCount") == "2")
    for key, bad in (("sameSz", "0"), ("layout", "RIGHT"), ("colCount", "3"),
                     ("sameGap", "-50"), ("sameGap", "999999"), ("type", "BALANCE")):
        original = two.get(key)
        two.set(key, bad)
        assert _fast_pages(index.document) is None
        two.set(key, original)
    right = next(n for _, n in index.document.archive.locations if n.get("columnBreak") == "1")
    right.set("columnBreak", "0")
    assert _fast_pages(index.document) is None


def test_two_column_overflow_retains_continuations_once(tmp_path):
    source = tmp_path / "overflow.hwpx"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("목차")
        left = doc.add_paragraph("漢字" * 26000).element
        _columns(left, 2, gap=1800)
        doc.add_paragraph("마지막 열").element.set("columnBreak", "1")
        _restore_columns(doc.add_paragraph("본문").element, None)
        for i in range(10):
            doc.add_paragraph(f"한 단 본문 {i}")
        doc.save_to_path(source)
    index = read_hwpx_pages(source)
    assert index.mode == "빠른 쪽 배치 추정"
    assert len(index.pages) > 10 and all(index.pages)
    rows = (row for page in index.pages for row in page)
    assert [(n, "".join(r.text for r in group)) for n, group in groupby(rows, key=lambda r: r.paragraph)] == [
        (p.id, p.text) for p in index.document.paragraphs
    ]
