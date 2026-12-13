from types import SimpleNamespace

import pytest

from yeone_ocr import contents_mapping as mapping
from yeone_ocr.ai_document_edit import Paragraph


class PDF(list):
    def get_toc(self):
        return [[1, "목록", 2], [1, "권제1", 4]]


def document(*texts):
    return SimpleNamespace(paragraphs=tuple(
        Paragraph(i, "section0", text, "", "LEFT", text != "目錄")
        for i, text in enumerate(texts, 1)
    ))


@pytest.fixture
def sample(monkeypatch):
    monkeypatch.setattr(mapping, "lines", lambda page: [(t,) for t in page])
    monkeypatch.setattr(mapping, "_reading_lines", lambda page: [])
    first = "1.甲乙丙丁戊己庚辛壬癸"
    last = "2.子丑寅卯辰巳午未申酉戌亥"
    doc = document("서문", "目錄", first, "(15)", "…", last + "目錄終", "본문")
    pdf = PDF([["서문"], ["目录", first + "…(15)"], [last, "目录终"], ["본문"]])
    return doc, pdf


@pytest.mark.parametrize("outline", [True, False])
def test_contents_title_and_short_folios(sample, outline):
    doc, pdf = sample
    if not outline:
        pdf.get_toc = lambda: []
    spans = mapping.contents_ranges(doc, pdf)
    assert spans == {2: doc.paragraphs[1:5], 3: doc.paragraphs[5:6]}
    assert not spans[2][0].editable
    assert spans[2][0] is doc.paragraphs[1]


def test_unverified_tail_is_not_silently_added(sample):
    doc, pdf = sample
    pdf[1][1] = pdf[1][1].replace("15", "42")
    assert 2 not in mapping.contents_ranges(doc, pdf)


def test_ambiguous_title_or_mismatched_source(sample):
    doc, pdf = sample
    ambiguous = document("目錄", *(p.text for p in doc.paragraphs))
    assert mapping.contents_ranges(ambiguous, pdf) == {}
    pdf[1] = ["目录", "관련 없는 다른 문서의 목차"]
    assert mapping.contents_ranges(doc, pdf) == {}


def test_overlapping_source_ranges_are_rejected(sample):
    doc, pdf = sample
    pdf[2].append(pdf[1][1])
    assert mapping.contents_ranges(doc, pdf) == {}
