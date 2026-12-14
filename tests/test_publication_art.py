"""Book artwork must not erase marked content or overflow its printed page."""
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pymupdf
import pytest
from lxml import etree

from yeone_ocr.blocks import Block
from yeone_ocr.hwpx_builder import build_hwpx
from yeone_ocr.publication_art import cover_blocks
from yeone_ocr.verify import check_hwpx_file


def _book(tmp_path, length=24):
    path = tmp_path / "art.pdf"
    with pymupdf.open() as pdf:
        for n in range(1, length + 1):
            page = pdf.new_page(width=130, height=206)
            if n == 2:  # Dark but completely empty backing.
                page.draw_rect(page.rect, color=None, fill=(.08, .08, .08))
            elif n != 5:
                page.draw_rect(page.rect, color=None, fill=(.15, .24, .35))
                page.draw_rect((12, 30, 105, 54), color=None, fill=(.7, .6, .4))
            else:
                page.insert_text((30, 50), "Title")
        pdf.save(path)
    return SimpleNamespace(pdf=path), [{"pdf_page": n} for n in range(1, length + 1)]


def _text(n, text="원문"):
    return Block(type="para", page=n, text=text, kind="본문")


def test_real_images_trace_new_pages_and_printable_bounds(tmp_path):
    args, originals = _book(tmp_path)
    blocks = [_text(1, "본초"), _text(1, "發明"), _text(3), _text(4), _text(5, "Title"),
              _text(12, "본문"), _text(24, "12345")]
    shaped, archive = cover_blocks(blocks, args, originals, tmp_path)
    assert archive == {1: "본초\n發明", 3: "원문", 4: "원문", 24: "12345"}
    assert [b.page for b in shaped if b.type == "image"] == [1, 3, 4, 24]
    assert all(Path(b.path).parent == tmp_path for b in shaped if b.type == "image")
    assert shaped[3].layout["page_break_before"] and not blocks[4].layout
    assert shaped[4] is blocks[5]  # dark interior page remains editable

    output = tmp_path / "test.hwpx"
    trace = []
    stats = build_hwpx(shaped, str(output), edited=True, preset="basic", page_trace=trace)
    assert stats["images_in_file"] == 4 and stats["page_breaks"] == 4
    assert not check_hwpx_file(str(output))
    with ZipFile(output) as z:
        sec = etree.fromstring(z.read("Contents/section0.xml"))
        head = etree.fromstring(z.read("Contents/header.xml"))
    paragraphs = sec.findall("{*}p")
    assert len(trace) == len(paragraphs)
    art = [(t, p) for t, p in zip(trace, paragraphs) if t and t[1] == "image"]
    assert [t for t, _ in art] == [(n, "image", "표지", False, False) for n in (1, 3, 4, 24)]
    assert [p.get("pageBreak", "0") for _, p in art] == ["0", "1", "1", "1"]
    assert [p.get("pageBreak") for t, p in zip(trace, paragraphs) if t and t[0] == 5] == ["1"]
    paper = sec.find(".//{*}pagePr")
    margin = paper.find("{*}margin")
    height = int(paper.get("height")) - sum(int(margin.get(k)) for k in ("top", "bottom", "header", "footer"))
    for _, p in art:
        picture = p.find(".//{*}pic")
        assert 0 < int(picture.find("{*}sz").get("height")) < height
        fmt = head.find(f".//{{*}}paraPr[@id='{p.get('paraPrIDRef')}']")
        assert fmt.find("{*}align").get("horizontal") == "CENTER"


@pytest.mark.parametrize("special", [
    Block(type="para", page=1, text="memo", memos=[(0, "유지")]),
    Block(type="heading", page=1, text="title", anchors=[(0, "제목")]),
    Block(type="image", page=1, path="existing.png"),
    Block(type="table", page=1, rows=[["한글"]]),
    Block(type="para", page=1, text="장문" * 300),
])
def test_whole_page_is_protected(tmp_path, special):
    args, records = _book(tmp_path)
    blocks = [_text(1), special, _text(2), _text(5), _text(10)]
    assert cover_blocks(blocks, args, records, tmp_path) == (blocks, {})
    assert not list(tmp_path.glob("*.jpg"))


def test_preserves_scope_and_existing_breaks(tmp_path):
    args, records = _book(tmp_path)
    first, second, third = _text(1), _text(3), _text(4)
    third.layout["page_break_before"] = True
    blocks = [first, second, third]
    args.no_page_breaks = True
    assert cover_blocks(blocks, args, records, tmp_path) == (blocks, {})
    args.no_page_breaks = False
    args.display = "simple"
    assert cover_blocks(blocks, args, records, tmp_path) == (blocks, {})
    args.hwpx_publication = True
    assert cover_blocks(blocks, args, records, tmp_path)[1] == {1: "원문", 3: "원문", 4: "원문"}
    args.display = "standard"
    result, archive = cover_blocks(blocks, args, [records[2]], tmp_path)
    assert archive == {3: "원문"} and result[0] is first and result[2] is third
    args, records = _book(tmp_path, length=5)
    assert cover_blocks(blocks, args, records, tmp_path) == (blocks, {})
