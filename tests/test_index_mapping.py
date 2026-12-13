import json
from types import SimpleNamespace

import pytest

from yeone_ocr.ai_document_edit import Paragraph
from yeone_ocr.index_mapping import index_ranges


class Source:
    def __init__(self, path):
        self.name = str(path)

    def __len__(self):
        return 4


def make_book(tmp_path):
    path = tmp_path / "source.pdf"
    original = Source(path)
    folder = tmp_path / "source_YeonE_OCR" / "작업자료"
    readings = folder / "readings"
    readings.mkdir(parents=True)
    (folder / "source.json").write_text(json.dumps({"path": str(path)}), encoding="utf8")
    texts = ["序文", "藥名索引 請讀者注意"]
    for n, first in ((2, 10), (3, 20), (4, 30)):
        raw = ["药名索引", "请读者注意"] if n == 2 else []
        for i, name in enumerate(["藥物", "대추", "生薑", "감초", "木香", "杏仁"], first):
            raw.extend([name, str(i)])
            texts.append(f"{name}\t{i}" if n != 4 else f"普通文段{name} {i}")
        raw.append(str(n + 100))
        regions = [{"paragraphs": [{"columns": [{"text": s}]}],
                    "bbox": [910 if j == len(raw) - 1 else 100, 10, 930, 200]}
                   for j, s in enumerate(raw)]
        reading = {"file": path.name, "pdf_page": n,
                   "merged": {"pdf_page": n, "print_page": n + 100, "regions": regions}}
        (readings / f"p{n:03d}.json").write_text(json.dumps(reading), encoding="utf8")
    paragraphs = tuple(Paragraph(i, "s", t, "", "LEFT", True) for i, t in enumerate(texts, 1))
    return SimpleNamespace(paragraphs=paragraphs), original, readings


def test_index_mapping_preserves_ids_and_skips_unrelated_material(tmp_path):
    doc, original, _ = make_book(tmp_path)
    assert index_ranges(doc, original) == {2: doc.paragraphs[1:8], 3: doc.paragraphs[8:14]}


@pytest.mark.parametrize("issue", ["foreign", "missing", "truncated", "wrong_page", "heading"])
def test_unverified_or_incomplete_index_header_is_not_used(tmp_path, issue):
    doc, original, readings = make_book(tmp_path)
    page = readings / "p002.json"
    data = json.loads(page.read_text(encoding="utf8"))
    if issue == "foreign":
        (readings.parent / "source.json").write_text('{"path":"other.pdf"}', encoding="utf8")
    elif issue == "missing":
        page.unlink()
    elif issue == "truncated":
        page.write_text('{"file":', encoding="utf8")
    else:
        if issue == "wrong_page":
            data["merged"]["pdf_page"] = 3
        else:
            data["merged"]["regions"][0]["paragraphs"][0]["columns"][0]["text"] = "序文"
        page.write_text(json.dumps(data), encoding="utf8")
    assert index_ranges(doc, original) == {}


@pytest.mark.parametrize("issue", ["digits", "names", "missing"])
def test_index_mapping_stops_at_uncertain_page(tmp_path, issue):
    doc, original, readings = make_book(tmp_path)
    page = readings / "p003.json"
    if issue == "missing":
        page.unlink()
    else:
        data = json.loads(page.read_text(encoding="utf8"))
        regions = data["merged"]["regions"]
        for r in regions[1::2] if issue == "digits" else regions[:-1:2]:
            r["paragraphs"][0]["columns"][0]["text"] = "777" if issue == "digits" else "다른이름"
        page.write_text(json.dumps(data), encoding="utf8")
    assert index_ranges(doc, original) == {2: doc.paragraphs[1:8]}
