"""The book's title stands over the left pages and the chapter over the right ones."""
import re
import unicodedata
from types import SimpleNamespace
from unittest.mock import patch
from zipfile import ZipFile

import pytest

from yeone_ocr import document_format as fmt
from yeone_ocr.running_heads import title_of
from yeone_ocr.state import Work
from test_publication_progress import export, source


@pytest.mark.parametrize("name,title", [
    ("지리정종.pdf", "지리정종"), ("지리정종 - test2(번체).pdf", "지리정종"), ("地理正宗_스캔 (466쪽).pdf", "地理正宗"),
    ("지리정종 20240501.pdf", "지리정종"), ("scan0001.pdf", ""), ("book.pdf", ""), ("원본의 이해.pdf", "원본의 이해"), ("", ""), ("돈황사본.pdf", "돈황사본"), ("동의보감(권1).pdf", "동의보감(권1)"),
    ("개보본초 - 10쪽 test.pdf", "개보본초"), (unicodedata.normalize("NFD", "지리정종.pdf"), "지리정종"),
])
def test_title_from_the_file_name(name, title):
    assert title_of(name) == title


def test_format_keeps_the_title_to_one_book():
    assert fmt.clean({"running": False, "book_title": " 지리정종 "}) == {"running": False, "book_title": "지리정종"}
    with pytest.raises(ValueError):
        fmt.clean({"running": "예"})
    assert fmt.common({})  # settings of an earlier version have no such entry


def made(tmp_path, **settings):
    records, args = source(tmp_path)
    args.hwpx_document_format = settings
    work = Work(args.pdf, str(tmp_path / "작업자료"))
    assert export(work, records, args)
    with ZipFile(next(work.out_dir.glob("*.hwpx"))) as z:
        return "".join(z.read(n).decode() for n in sorted(z.namelist()) if "section" in n)


def heads(xml):
    return [(m[1], re.sub("<[^>]+>", "", m[2])) for m in re.finditer(r'applyPageType="(\w+)">(.*?)</hp:header>', xml, re.S)]


def test_title_left_chapter_right_and_none_where_a_chapter_opens(tmp_path):
    xml = made(tmp_path, book_title="지리정종")
    found = heads(xml)
    assert ("EVEN", "지리정종") in found and found.count(("EVEN", "지리정종")) == 1
    chapters = [text for side, text in found if side == "ODD"]
    assert chapters and "지리정종" not in chapters
    assert xml.count("<hp:pageHiding ") == len(chapters)
    assert len(set(re.findall(r'<hp:header id="(\d+)"', xml))) == len(found)


def test_running_heads_can_be_left_out(tmp_path):
    xml = made(tmp_path, running=False)
    assert "<hp:header " not in xml and "<hp:pageHiding " not in xml


class Page:
    """Paragraphs of a page as the heads see them."""

    def __init__(self, monkeypatch, title="지리정종"):
        from lxml import etree
        from yeone_ocr import running_heads
        from yeone_ocr.ai_document_edit import HP
        self.new = lambda: etree.fromstring(f'<p xmlns="{HP[1:-1]}"><run charPrIDRef="0"/></p>')
        page = etree.fromstring(f'<sec xmlns="{HP[1:-1]}"><pagePr><margin header="4252"/></pagePr></sec>')
        doc = SimpleNamespace(header_name="h", archive=SimpleNamespace(roots={"s": page}))
        monkeypatch.setattr(running_heads, "_style", lambda *_: {"id": "1", "paraPrIDRef": "1", "charPrIDRef": "1"})
        self.heads = running_heads.Heads(SimpleNamespace(doc=doc, width=40000), title)


def sides(node):
    return [e.get("applyPageType") for e in node.iter("{*}header")], len(list(node.iter("{*}pageHiding")))


def test_a_volume_and_its_first_chapter_share_a_page(monkeypatch):
    page = Page(monkeypatch)
    volume, chapter = page.new(), page.new()
    page.heads.paragraph(volume, "권제목", "卷一", True)
    page.heads.paragraph(chapter, "장제목", "第一章", True, [volume])
    assert sides(volume) == (["EVEN"], 1) and sides(chapter) == (["ODD"], 0)


def test_imprint_after_the_text_opens_without_a_head(tmp_path):
    from yeone_ocr import publication
    records, args = source(tmp_path)
    args.hwpx_document_format = {"book_title": "지리정종"}
    work = Work(args.pdf, str(tmp_path / "작업자료"))
    usual = publication._row_plan

    def last_page_is_the_imprint(*a, **kw):
        plan = usual(*a, **kw)
        rows = plan["edits"][0]["rows"]
        if rows[0].get("page_break") == "start":
            for row in rows:
                row["_role"] = "판권"
        return plan

    with patch.object(publication, "_row_plan", last_page_is_the_imprint):
        assert export(work, records, args)
    with ZipFile(next(work.out_dir.glob("*.hwpx"))) as z:
        xml = "".join(z.read(n).decode() for n in sorted(z.namelist()) if "section" in n)
    opened = re.findall(r'<hp:p [^>]*pageBreak="1".*?</hp:p>', xml, re.S)
    assert opened and "<hp:header " in xml
    for paragraph in opened:
        assert "<hp:pageHiding " in paragraph and "<hp:header " not in paragraph
