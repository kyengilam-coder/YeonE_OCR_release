from collections import Counter
import json
from types import SimpleNamespace

import pymupdf
import pytest

from yeone_ocr.ai_document_edit import Paragraph
from yeone_ocr.pdf_parallel import parallel_groups, parallel_ranges, uncertain_columns


def sample(tmp_path, mode=""):
    path = tmp_path / "book.pdf"
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(path)
    folder = tmp_path / "book_YeonE_OCR" / "작업자료"
    records = folder / "readings"
    records.mkdir(parents=True)
    (folder / "source.json").write_text(json.dumps({"path": str(path)}), encoding="utf8")
    lines = [
        (230, "轉動者, 君", 530, "臣禹錫等謹按『蜀本』"),
        (115, "山茱萸平, 治風氣. 臣", 530, "人蔘微溫"),
        (115, "竝桂心大熱. 吹鼻中, 主風", 530, "防風溫"),
        (220, "喑, 君", 530, "天雄溫, 大溫"),
        (85, "頭面風", 530, "『藥對』"),
        (115, "牛膝平", 530, "白芷溫"),
        (115, "細辛溫", 530, "杜若微溫"),
        (115, "葛根平", 530, "石斛平"),
        (115, "白薇寒", 530, "茯神平"),
        (115, "莽草溫", 530, "辛夷溫"),
    ]
    regions, text = [], ""
    for j, (x, left, xx, right) in enumerate(lines):
        for pos, value in ((x, left), (xx, right)):
            y = 100 + j * 30
            text += value
            width = 600 if mode == "full" and pos == 115 else 210
            regions.append({"bbox": [y, pos, y + 22, pos + width], "reading_direction": "가로",
                            "paragraphs": [{"columns": [{"text": value.replace("溫", "温")}]}]})
    d = {"file": path.name, "pdf_page": 1, "merged": {"regions": regions}}
    (records / "p001.json").write_text(json.dumps(d) if mode != "truncated" else "{", encoding="utf8")
    p = Paragraph(1, "s", text, "", "LEFT", mode != "protected")
    doc = SimpleNamespace(paragraphs=(p, p) if mode == "repeated" else (p,))
    return doc, path


def test_parallel_entries_read_down_each_column_preserving_text(tmp_path):
    doc, path = sample(tmp_path)
    with pymupdf.open(path) as original:
        assert parallel_ranges(doc, original) == {1: doc.paragraphs}
        pairs = parallel_groups(original[0], doc.paragraphs)
    assert pairs[:4] == [
        ("약재 계속", "轉動者, 君"), ("약재 항목", "山茱萸平, 治風氣. 臣"),
        ("약재 항목", "竝桂心大熱. 吹鼻中, 主風喑, 君"), ("분류 표제", "頭面風"),
    ]
    assert pairs[9] == ("오른쪽 인용 표제", "臣禹錫等謹按『蜀本』")
    assert pairs[12] == ("약재 항목", "天雄溫, 大溫")
    assert Counter("".join(doc.paragraphs[0].text.split())) == Counter(
        "".join("".join(t.split()) for _, t in pairs))


@pytest.mark.parametrize("mode", ["full", "truncated", "protected", "repeated"])
def test_parallel_ranges_reject_unsupported_layout_or_unverified_match(tmp_path, mode):
    doc, path = sample(tmp_path, mode)
    with pymupdf.open(path) as original:
        assert not parallel_ranges(doc, original)


def _without_records(tmp_path, *, order="rows"):
    """A book that was moved without its separate OCR data directory."""
    path = tmp_path / "moved.pdf"
    left = ["山茱萸平, 治風氣. 臣", "桂心大熱. 吹鼻中, 主風", "喑, 君", "牛膝平", "細辛溫",
            "葛根平", "黃花微寒", "虎掌微寒", "白薇寒", "莽草溫"]
    right = ["人蔘微溫", "防風溫", "天雄溫, 大溫", "白芷溫", "杜若微溫",
             "石斛平", "蒲黃平", "白鮮皮寒", "茯神平", "辛夷溫"]
    with pymupdf.open() as pdf:
        page = pdf.new_page(width=450, height=520)
        for j in range(10):
            page.insert_text((30, 60+j*30), "連續正文並無分欄，也沒有藥名和性味的列表。", fontname="china-t")
        page = pdf.new_page(width=450, height=520)
        for j, (l, r) in enumerate(zip(left, right)):
            # Preserve source spelling even when embedded OCR has one more glyph.
            if order == "drift":
                l = l.replace("山茱萸", "山莱英").replace("葛根", "葛草根")
            for x, value in ((98 if j == 2 else 47, l), (240, r)):
                page.insert_text((x, 70+j*35), value, fontname="china-t", fontsize=11)
        page.insert_text((212, 495), "99")
        pdf.save(path)
    pairs = list(zip(left, right))
    if order == "drift":
        pairs[4] = pairs[4][::-1]
    text = "".join(left+right) if order == "columns" else "".join(a+b for a, b in pairs)
    p = Paragraph(1, "s", text, "", "LEFT", True)
    return SimpleNamespace(paragraphs=(p,)), path, left, right


@pytest.mark.parametrize("order", ["rows", "columns", "drift"])
def test_missing_readings_use_verified_text_layer_without_changing_source(tmp_path, order):
    doc, path, left, right = _without_records(tmp_path, order=order)
    with pymupdf.open(path) as pdf:
        assert not uncertain_columns(pdf[0])
        assert uncertain_columns(pdf[1])
        assert not parallel_ranges(doc, pdf, [1])
        assert parallel_ranges(doc, pdf, [2]) == {2: doc.paragraphs}
        groups = parallel_groups(pdf[1], doc.paragraphs)
    assert [text for _,text in groups] == [left[0], left[1]+left[2], *left[3:], *right]
    assert [i for i, (role, _) in enumerate(groups) if role.startswith("오른쪽 ")] == [9]


def test_ambiguous_or_unmatched_source_only_flags_column_geometry(tmp_path):
    doc, path, *_ = _without_records(tmp_path)
    p, = doc.paragraphs
    duplicate = Paragraph(2, "s", p.text, "", "LEFT", True)
    unrelated = Paragraph(1, "s", "夏日平和溫暖春天寒冷" * 16, "", "LEFT", True)
    with pymupdf.open(path) as pdf:
        assert uncertain_columns(pdf[1])
        assert not parallel_ranges(SimpleNamespace(paragraphs=(p, duplicate)), pdf)
        assert not parallel_ranges(SimpleNamespace(paragraphs=(unrelated,)), pdf)
        assert parallel_groups(pdf[1], (unrelated,)) is None


def test_no_scanning_unselected_pages_or_books_without_medicine_candidates(tmp_path):
    doc, path, *_ = _without_records(tmp_path)

    class Spy:
        accesses = []

        def __len__(self):
            return 100

        def __getitem__(self, i):
            self.accesses.append(i)
            return pdf[i]

    with pymupdf.open(path) as pdf:
        plain = SimpleNamespace(paragraphs=(Paragraph(1, "s", "ordinary prose", "", "LEFT", True),))
        assert not parallel_ranges(plain, Spy())
        assert not Spy.accesses
        assert parallel_ranges(doc, Spy(), numbers=[2]) == {2: doc.paragraphs}
        assert Spy.accesses == [1]
