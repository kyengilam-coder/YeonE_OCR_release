"""Round-trip synthetic pages without OCR, credentials or network access."""
import json

import pymupdf
import pytest
from hwpx import HwpxDocument
from lxml import etree

from yeone_ocr.ai_document_edit import Document, HH, HP, prepare_preview

TITLE = "本草第一卷"
FIRST = [(90, TITLE), (36, "128.青芝味酸，平。"), (16, "主明目，補肝氣，安精魂，一名龍芝。"),
         (36, "唐本注云：不忘強志。"), (36, "129.赤芝味苦，平。主胸中結")]
SECOND = [(16, "益心氣，補中，增智慧，不忘。"), (36, "陶隱居云：此則應生衡山也。"),
          (36, "130.黃芝味甘，平。"), (16, "主心腹五邪，益脾氣，安神。")]
LAST = [(20, "最後另起的一段文字，留待核對原書內容，保存全部字句。")]


def book(tmp_path, *, force_break=False):
    pdf, source = tmp_path / "book.pdf", tmp_path / "book.hwpx"
    with pymupdf.open() as f:
        for lines in (FIRST, SECOND, FIRST, [(20, "空白")], LAST):
            page = f.new_page(width=350, height=350)
            for i, (x, text) in enumerate(lines):
                page.insert_text((x, 55 + i * 22), text, fontname="china-t", fontsize=11)
        f.save(pdf)
    with HwpxDocument.new() as f:
        title = f.add_paragraph(TITLE).element
        title.set("pageBreak", "1")
        run = title.find(HP + "run")
        etree.SubElement(etree.SubElement(run, HP + "ctrl"), HP + "bookmark", name="volume")
        for lines in (FIRST[1:], SECOND, LAST):
            para = f.add_paragraph("".join(text for _, text in lines))
            if force_break and lines is SECOND:
                para.element.set("pageBreak", "1")
        f.add_paragraph("範圍外")
        f.save_to_path(source)
    return pdf, source, tmp_path / "preview.hwpx", "원본처럼 정리"


def test_range_reflows_entries_and_preserves_bookmark_and_unmatched_pages(tmp_path):
    args = book(tmp_path)
    before = Document(args[1])
    raw = args[1].read_bytes()
    preview = prepare_preview(*args, layout="local", pdf_pages="1-5")
    assert args[1].read_bytes() == raw
    assert [c.source_pages for c in preview.changes] == [(1, 2), (5,)]
    assert preview.skipped_edits == 2
    assert all(any(f"PDF {n}쪽" in message for message in preview.warnings) for n in (3, 4))
    result = Document(args[2])
    title = next(p for p in before.paragraphs if p.text == TITLE)
    assert not title.editable and result.paragraphs[title.id - 1] == title
    title_node = result.archive.locations[title.id - 1][1]
    assert title_node.get("pageBreak") == "1"
    assert title_node.find(".//" + HP + "bookmark").get("name") == "volume"
    assert result.paragraphs[-1].text == "範圍外"

    rows = result.paragraphs[title.id:title.id + 5]
    assert [p.style.split()[1] for p in rows] == ["약물", "주해", "약물", "주해", "약물"]
    assert all(p.alignment == "LEFT" for p in rows)
    assert rows[0].text.startswith("128. 青芝 味酸, 平. 主明目, ")
    assert "主胸中結益心氣" in rows[2].text
    assert rows[4].text.startswith("130. 黃芝 ")
    char_props = {c.get("id"): c for c in result.header.iter(HH + "charPr")}
    runs = result.archive.locations[rows[0].id - 1][1].findall(HP + "run")
    assert [run.findtext(HP + "t") for run in runs
            if char_props[run.get("charPrIDRef")].find(HH + "bold") is not None] == ["青芝"]
    sizes = [int(char_props[result.styles[p.style].get("charPrIDRef")].get("height")) for p in rows]
    assert sizes[1] < sizes[0] == sizes[2] == sizes[4]


def test_existing_page_break_prevents_join(tmp_path):
    args = book(tmp_path, force_break=True)
    preview = prepare_preview(*args, layout="local", pdf_pages="1-2")
    assert [c.source_pages for c in preview.changes] == [(1,), (2,)]
    result = Document(args[2])
    tail = next(p for p in result.paragraphs if p.text.startswith("益心氣"))
    assert result.archive.locations[tail.id - 1][1].get("pageBreak") == "1"


class FakeAI:
    def __init__(self):
        self.calls = []

    def request(self, **kwargs):
        groups = json.loads(kwargs["prompt"])["groups"]
        self.calls.append(groups)
        assert len(kwargs["images"]) == 1
        assert not any(t in kwargs["prompt"] for t in (TITLE, "範圍外", "最後另起"))
        rows = [dict(group=g["group"], starts_with="", role=g["role"]) for g in groups]
        return json.dumps(dict(paragraphs=rows, reply="ok")), True, "", {}, ""


@pytest.mark.parametrize("confirm", [None, lambda *_: False])
def test_ai_range_requires_confirmation_before_sending(tmp_path, confirm):
    args, ai = book(tmp_path), FakeAI()
    with pytest.raises(ValueError, match="전송하지"):
        prepare_preview(*args, layout="ai", pdf_pages="1-4", client=ai, confirm_scope=confirm)
    assert not ai.calls and not args[2].exists()


def test_ai_range_confirms_once_and_only_sends_matched_pages(tmp_path):
    args, ai = book(tmp_path), FakeAI()
    prompts = []

    def approve(span, description):
        assert not ai.calls
        prompts.append(span)
        return True

    preview = prepare_preview(*args, layout="ai", pdf_pages="1-4", client=ai, confirm_scope=approve)
    assert len(prompts) == 1 and "1-4" in prompts[0]
    assert len(ai.calls) == 2 and preview.skipped_edits == 2
    assert ai.calls[0][0]["text"].startswith("128.")
    assert ai.calls[1][0]["text"].startswith("益心氣")


def test_cancel_after_first_ai_call_does_not_publish_partial_preview(tmp_path):
    args, ai = book(tmp_path), FakeAI()
    with pytest.raises(InterruptedError):
        prepare_preview(*args, layout="ai", pdf_pages="1,2", client=ai,
                        confirm_scope=lambda *_: True, stop=lambda: bool(ai.calls))
    assert len(ai.calls) == 1 and not args[2].exists()


@pytest.mark.parametrize("spec", ["0,1", "2-1", "1,6", "1-2,"])
def test_invalid_range_rejected_before_confirmation_or_ai(tmp_path, spec):
    args, ai = book(tmp_path), FakeAI()
    with pytest.raises(ValueError, match="PDF 쪽"):
        prepare_preview(*args, layout="ai", pdf_pages=spec, client=ai,
                        confirm_scope=lambda *_: pytest.fail("invalid range reached confirmation"))
    assert not ai.calls and not args[2].exists()



def test_reedit_across_joined_paragraph(tmp_path):
    args = book(tmp_path)
    first = prepare_preview(*args, layout="local", pdf_pages="1-2")
    again = tmp_path / "again.hwpx"
    second = prepare_preview(args[0], first.path, again, args[3], layout="local", pdf_pages="1-2")
    assert not second.skipped_edits
    assert second.changes[0].source_pages == (1, 2)
    assert Document(first.path).paragraphs == Document(again).paragraphs


def test_invalid_layout_response_uses_verified_local_rows(tmp_path):
    args = book(tmp_path)

    class Incomplete:
        def request(self, **kwargs):
            return '{"paragraphs":[]}', True, "", {}, "test"

    draft = prepare_preview(*args, layout="ai", pdf_pages="1-2", client=Incomplete(),
                            confirm_scope=lambda *_: True)
    assert len(draft.warnings) == 2 and "로컬 배치" in draft.reply
    assert [p.text[:4] for p in draft.changes[0].after if "약물" in p.style] == ["128.", "129.", "130."]
