from itertools import groupby

from hwpx import HwpxDocument
from lxml import etree

from yeone_ocr.ai_document_edit import HP
from yeone_ocr.ai_document_pages import _fast_pages, read_hwpx_pages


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
