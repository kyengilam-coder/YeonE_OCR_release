from types import SimpleNamespace
from zipfile import ZipFile

import pymupdf
import pytest

from yeone_ocr import script_detection as sd
from yeone_ocr.source_layout_hwpx import write_source_hwpx

KOREAN = "생약학은 약용 식물의 성분과 효능을 연구하는 학문이다 甘草 人蔘"
CHINESE = "神農本草經曰甘草味甘平主五臟六腑寒熱邪氣堅筋骨長肌肉倍力"


def _pdf(lines, pages=3):
    doc = pymupdf.open()
    for _ in range(pages):
        page = doc.new_page(width=420, height=595)
        for index, line in enumerate(lines):
            page.insert_text((40, 80 + 20 * index), line, fontname="korea", fontsize=10)
    return doc


class FakeWork:
    def __init__(self):
        self.state = {}

    def load_state(self):
        return dict(self.state)

    def save_state(self, state):
        self.state = dict(state)


def test_text_layer_with_hangul_is_korean():
    with _pdf([KOREAN, KOREAN]) as doc:
        found = sd.detect_korean(doc, [1, 2, 3], probe=False)
    assert found["korean"] is True and found["source"] == "text_layer"


def test_chinese_text_layer_with_a_korean_heading_is_not_korean():
    with _pdf([CHINESE, CHINESE, CHINESE, "제1장"]) as doc:
        found = sd.detect_korean(doc, [1, 2, 3], probe=False)
    assert found["korean"] is False


def test_no_text_layer_and_no_tesseract_leaves_the_question_open(monkeypatch):
    from ab_ocr import ocr
    monkeypatch.setattr(ocr, "doctor", lambda **_: {"available": False, "languages": []})
    with _pdf([]) as doc:
        assert sd.detect_korean(doc, [1, 2], source="unused.pdf") is None


def test_tesseract_probe_reads_hangul_when_the_scan_has_no_text_layer(monkeypatch):
    from ab_ocr import ocr
    monkeypatch.setattr(ocr, "doctor", lambda **_: {"available": True, "languages": ["chi_tra", "eng", "kor"]})
    words = [{"text": word, "confidence": 91.0} for word in KOREAN.split()] * 3
    words.append({"text": "의의의의의의의의의의의의의의의의", "confidence": 12.0})   # low confidence: ignored
    calls = []

    def recognize(source, **kwargs):
        calls.append(kwargs["languages"])
        return SimpleNamespace(words=words)

    with _pdf([]) as doc:
        found = sd.detect_korean(doc, [1, 2, 3], source="scan.pdf", recognize=recognize)
    assert found["korean"] is True and found["source"] == "tesseract_probe"
    assert calls and set(calls) == {"kor+chi_tra"} and len(calls) <= 2


def test_ensure_profile_switches_a_korean_book_to_mixed_once():
    args = SimpleNamespace(local_profile="traditional", local_profile_check=True)
    work, logs = FakeWork(), []
    with _pdf([KOREAN, KOREAN]) as doc:
        assert sd.ensure_profile(args, doc, work, [1, 2, 3], log=logs.append) is True
    assert args.local_profile == "mixed" and "한글·한자 혼용" in logs[0]
    assert work.state["local_profile_detection"]["korean"] is True

    again = SimpleNamespace(local_profile="traditional", local_profile_check=True)
    assert sd.ensure_profile(again, None, work, [1, 2, 3], log=logs.append) is True   # cached: no document read
    assert again.local_profile == "mixed"


@pytest.mark.parametrize("profile,check", [("mixed", True), ("traditional", False)])
def test_ensure_profile_keeps_mixed_and_respects_the_opt_out(profile, check):
    args = SimpleNamespace(local_profile=profile, local_profile_check=check)
    with _pdf([KOREAN, KOREAN]) as doc:
        assert sd.ensure_profile(args, doc, FakeWork(), [1, 2, 3], log=lambda _: None) is False
    assert args.local_profile == profile


def test_ensure_profile_keeps_a_chinese_book_traditional():
    args = SimpleNamespace(local_profile="traditional", local_profile_check=True)
    with _pdf([CHINESE, CHINESE]) as doc:
        assert sd.ensure_profile(args, doc, FakeWork(), [1, 2, 3], log=lambda _: None) is False
    assert args.local_profile == "traditional"


def test_mismatch_warning_names_pages_read_with_a_chinese_profile():
    state = {"local_profile_detection": {"korean": True, "reason": "원본 글자층"}}
    records = [{"pdf_page": 1, "local_first": {"profile": "traditional"}},
               {"pdf_page": 2, "local_first": {"profile": "mixed"}}]
    warning = sd.mismatch_warning(records, state)
    assert warning and "1쪽(1)" in warning
    assert sd.mismatch_warning(records[1:], state) is None
    assert sd.mismatch_warning(records, {}) is None


def test_source_layout_does_not_write_figure_labels_over_the_figure(tmp_path):
    target = tmp_path / "figure.hwpx"
    with pymupdf.open() as source:
        page = source.new_page(width=420, height=595)
        page.insert_text((40, 80), "Body line above the figure")
        page.draw_rect(pymupdf.Rect(60, 200, 300, 400), color=(0, 0, 0), width=2)
        page.insert_text((120, 300), "HOH OGlc", fontsize=24)
        page.insert_text((40, 500), "Body line below the figure")
        h, w = page.rect.height, page.rect.width
        figure = [round(190 / h * 1000), round(50 / w * 1000), round(410 / h * 1000), round(310 / w * 1000)]
        records = [{"pdf_page": 1, "merged": {"regions": [{"kind": "도식", "bbox": figure}]}}]
        assert write_source_hwpx(source, source, records, target) == 1

    with ZipFile(target) as z:
        body = z.read("Contents/section0.xml").decode("utf-8")
    assert "Body line above the figure" in body and "Body line below the figure" in body
    assert "HOH" not in body and "OGlc" not in body
    assert "<hp:pic" in body
