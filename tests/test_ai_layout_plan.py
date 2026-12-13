"""AI layout design end-to-end, with generated documents and an offline client."""
import json

import pymupdf
import pytest
from hwpx import HwpxDocument

from yeone_ocr import ai_layout_plan as design
from yeone_ocr import layout_sampling
from yeone_ocr.ai_document_edit import Document, HC, HH, HP, prepare_preview

HEADING = "山中手記"
PROSE = "朝日照山林，行人沿石徑至小屋。窗外竹影映入書房，庭中有鳥鳴。"
ENTRIES = "1.青芝味酸，平。林間見白花，葉形細長。陶氏云：春雨初晴。2.赤芝味苦，微溫。"


def profile(n, kind="prose", **options):
    values = dict(page=n, kind=kind, body_tenths=123, small_tenths=91,
                  heading_tenths=168, line_percent=147, indent_chars=1, bold_names=False,
                  true_headings=[], rationale="제목과 본문을 구분합니다.", check="열 순서 확인")
    values.update(options)
    return values


class OfflineDesigner:
    def __init__(self, *profiles):
        self.profiles = profiles
        self.calls = []

    def request(self, **kw):
        self.calls.append(kw)
        return json.dumps({"profiles": self.profiles}), True, "stop", {}, "fake"


@pytest.fixture
def book(tmp_path):
    pdf, source = tmp_path / "sample.pdf", tmp_path / "sample.hwpx"
    with pymupdf.open() as f:
        for lines in ([(10, "外部")], [(10, HEADING), (34, PROSE)],
                      [(34, "1.青芝味酸，平。"), (10, "林間見白花，葉形細長。"),
                       (34, "陶氏云：春雨初晴。"), (34, "2.赤芝味苦，微溫。")]):
            page = f.new_page(width=400, height=300)
            for j, (x, text) in enumerate(lines):
                page.insert_text((x, 58 + 19*j), text, fontname="china-t", fontsize=11)
        f.save(pdf)
    with HwpxDocument.new() as f:
        for text in ("outside", HEADING + PROSE, ENTRIES, "after"):
            f.add_paragraph(text)
        f.save_to_path(source)
    return pdf, source, tmp_path / "preview.hwpx"


def _height(doc, p):
    ref = doc.styles[p.style].get("charPrIDRef")
    return int(next(c.get("height") for c in doc.header.iter(HH+"charPr") if c.get("id") == ref))


def test_design_confirms_exact_evidence_once_then_applies_validated_styles(book):
    pdf, source, output = book
    old = Document(source)
    prose, entries = old.paragraphs[-3:-1]
    ai = OfflineDesigner(profile(2, true_headings=[HEADING]), profile(3, "entries"))
    prompts = []

    def approve(label, detail):
        assert not ai.calls
        prompts.append(detail)
        return True

    saved = prepare_preview(*book, "지면 분석", layout="design", pdf_pages="2-3", client=ai,
                            history=["earlier chat"], model_name="offline", confirm_scope=approve)
    assert len(prompts) == 1
    assert all(f"PDF {n}쪽" in prompts[0] and str(p.id) in prompts[0]
               for n, p in [(2, prose), (3, entries)])
    call, = ai.calls
    assert call["model_name"] == "offline" and call["schema"] == design.SCHEMA
    assert json.loads(call["prompt"]) == {
        "instruction": "지면 분석",
        "pages": [{"page": n, "paragraphs": [{"id": p.id, "text": p.text}]}
                  for n, p in [(2, prose), (3, entries)]]}
    with pymupdf.open(pdf) as original:
        assert call["images"] == [original[n].get_pixmap(matrix=pymupdf.Matrix(3, 3),
                                                         alpha=False).tobytes("png") for n in (1, 2)]
    assert [c.source_pages for c in saved.changes] == [(2,), (3,)]
    assert "열 순서 확인" in saved.reply and "AI 설계" in saved.reply
    edited = Document(output)
    title, body, first, note, second = edited.paragraphs[-6:-1]
    assert title.text == HEADING and title.alignment == "CENTER"
    assert body.text.startswith("朝日照山林, ") and edited.paragraphs[-1].text == "after"
    assert [_height(edited, p) for p in (title, body, first, note, second)] == [1680, 1230, 1230, 910, 1230]
    prop = edited.properties[edited.styles[body.style].get("paraPrIDRef")]
    assert next(prop.iter(HH+"lineSpacing")).get("value") == "147"
    assert next(prop.iter(HC+"intent")).get("value") == "1230"
    assert len(edited.archive.locations[first.id-1][1].findall(HP+"run")) == 1
    assert Document(source).paragraphs == old.paragraphs


@pytest.mark.parametrize("confirm", [None, lambda *_: False])
def test_design_without_consent_never_requests_or_writes(book, confirm):
    ai = OfflineDesigner()
    with pytest.raises(ValueError, match="전송하지"):
        prepare_preview(*book, "", layout="design", pdf_pages="2", client=ai, confirm_scope=confirm)
    assert not ai.calls and not book[2].exists()


def test_unmatched_page_not_shared_and_cancelled_design_not_written(book):
    ai = OfflineDesigner(profile(2))
    with pytest.raises(ValueError, match="전송하지"):
        prepare_preview(*book, "", layout="design", pdf_pages="1", client=ai,
                        confirm_scope=lambda *_: pytest.fail("nothing to confirm"))
    assert not ai.calls
    with pytest.raises(InterruptedError):
        prepare_preview(*book, "", layout="design", pdf_pages="2", client=ai,
                        confirm_scope=lambda *_: True, stop=lambda: bool(ai.calls))
    assert len(ai.calls) == 1 and not book[2].exists()


@pytest.mark.parametrize("kind", ["hold", "index"])
def test_hold_or_disagreement_does_not_format_ambiguous_page(book, kind):
    ai = OfflineDesigner(profile(2, kind), profile(3, "entries"))
    result = prepare_preview(*book, "", layout="design", pdf_pages="2,3", client=ai,
                             confirm_scope=lambda *_: True)
    assert result.skipped_edits == 1 and result.changes[0].source_pages == (3,)
    assert any("PDF 2쪽" in warning for warning in result.warnings)
    assert Document(book[2]).paragraphs[-5] == Document(book[1]).paragraphs[-3]


@pytest.mark.parametrize("profiles", [
    [], [profile(1)], [profile(2), profile(2)], [profile(2, "unknown")],
    [profile(2, bold_names=1)], [profile(2, indent_chars=True)], [profile(2, line_percent=999)],
    [profile(2, small_tenths=124)], [profile(2, heading_tenths=113)],
    [profile(2, extra="unexpected")],
])
def test_plan_rejects_malformed_incomplete_or_out_of_scope_profiles(book, profiles):
    with pytest.raises(ValueError):
        design.validate({"profiles": profiles}, {2: Document(book[1]).paragraphs[-3:-2]})


def test_bounded_sampling_and_profile_reuse_by_kind(book):
    doc = Document(book[1])
    entries = doc.paragraphs[-2:-1]
    prose = doc.paragraphs[-3:-2]
    special = {n: (kind, entries) for n, kind in enumerate(
        ["index", "index", "contents", "columns", "columns", "contents", "columns"], 1)}
    samples = layout_sampling.samples_for(doc, None, range(1, 8), special, None, lambda: None)
    assert list(samples) == [1, 3, 4]
    headings = [HEADING, "없는 제목", "after", "，", "1"]
    plans = design.validate({"profiles": [profile(2, true_headings=headings)]}, {2: prose})
    assert plans[2].true_headings == (HEADING,)
    assert layout_sampling.select_profile(plans, 9, "prose") == plans[2]
    assert layout_sampling.select_profile(plans, 9, "entries") is None


def test_special_page_uses_design_instead_of_per_page_text_rewrite(tmp_path):
    pdf, source, output = (tmp_path / name for name in ("book.pdf", "book.hwpx", "preview.hwpx"))
    left = ["春草平", "夏花溫", "秋葉微寒", "冬梅溫", "白雲平", "晨露寒", "松葉溫", "溪石涼", "青果平", "紅花寒"]
    right = ["金木溫", "玉石平", "桃花微溫", "流水寒", "砂石寒", "靑葉平", "星草溫", "月花平", "山茶寒", "杏仁平"]
    regions = []
    with pymupdf.open() as f:
        page = f.new_page(width=400, height=400)
        for j, pair in enumerate(zip(left, right)):
            y = 150 + 60*j
            for x, text in zip((100, 560), pair):
                page.insert_text((x*.4, y*.4), text, fontname="china-t", fontsize=10)
                regions.append({"bbox": [y, x, y+24, x+135], "reading_direction": "가로",
                                "paragraphs": [{"columns": [{"text": text}]}]})
        f.save(pdf)
    raw = "".join(a+b for a, b in zip(left, right))
    with HwpxDocument.new() as f:
        f.add_paragraph(raw)
        f.add_paragraph("outside")
        f.save_to_path(source)
    folder = tmp_path / "book_YeonE_OCR" / "작업자료"
    readings = folder / "readings"
    readings.mkdir(parents=True)
    (folder / "source.json").write_text(json.dumps({"path": str(pdf)}), encoding="utf8")
    record = {"file": pdf.name, "pdf_page": 1, "merged": {"regions": regions}}
    (readings / "p001.json").write_text(json.dumps(record), encoding="utf8")

    ai = OfflineDesigner(profile(1, "columns", body_tenths=107))
    result = prepare_preview(pdf, source, output, "각 단 읽기 순서", layout="ai", client=ai,
                             pdf_pages="1", confirm_scope=lambda *_: True)
    call, = ai.calls
    assert call["schema"] == design.SCHEMA and "outside" not in call["prompt"]
    assert result.changes[0].source_pages == (1,)
    fresh = Document(output)
    entries = fresh.paragraphs[-21:-1]
    assert [p.text.replace(" ", "") for p in entries] == left + right
    assert all(_height(fresh, p) == 1070 for p in entries)
    second_column = fresh.archive.locations[entries[10].id-1][1]
    assert second_column.get("columnBreak") == "1"


def test_manual_samples_disclose_exact_scope_and_never_substitute(book):
    ai = OfflineDesigner(profile(3, "entries"))
    approvals = []
    for pages in ("1,3", "2-4"):
        with pytest.raises(ValueError):
            prepare_preview(*book, "", layout="design", pdf_pages="2-3", design_pages=pages, client=ai,
                            confirm_scope=lambda *args: approvals.append(args) or True)
    assert not approvals and not ai.calls
    result = prepare_preview(*book, "", layout="design", design_pages="3", client=ai,
                             confirm_scope=lambda *args: approvals.append(args) or True)
    assert len(approvals) == len(ai.calls) == 1
    assert [p["page"] for p in json.loads(ai.calls[0]["prompt"])["pages"]] == [3]
    assert {n for c in result.changes for n in c.source_pages} == {2, 3}
