import json

import pymupdf
import pytest
from hwpx import HwpxDocument

from yeone_ocr.ai_document_edit import Document, prepare_preview
from yeone_ocr import pdf_reflow as layout


def test_match_and_reflow_preserves_prose(tmp_path, monkeypatch):
    pdf = tmp_path / "source.pdf"
    hwpx = tmp_path / "source.hwpx"
    with pymupdf.open() as f:
        f.new_page()
        f.save(pdf)
    rows = [(32, 50, 300, 11, "First paragraph has many words"),
            (10, 65, 150, 11, "and ends here."),
            (32, 80, 300, 11, "Second paragraph begins here."),
            (175, 95, 280, 11, "Signed by the author"),
            (205, 110, 280, 11, "1990年1月")]
    monkeypatch.setattr(layout, "lines", lambda p: rows)
    with HwpxDocument.new() as f:
        for text in ["A separate heading", "First paragraph has many words and ends here. Second paragraph",
                     " begins here. Signed by the author1990年1月", "Unrelated material"]:
            f.add_paragraph(text)
        f.save_to_path(hwpx)
    old = Document(hwpx)
    a,b = layout.match(rows,old.paragraphs)
    assert a.text.startswith("First") and b.text.endswith("1月")
    args = dict(pdf_pages="1", hwpx_paragraphs="1")
    output = tmp_path / "local.hwpx"
    preview = prepare_preview(pdf,hwpx,output,"PDF 원본 맞춤",layout="local",client=object(),**args)
    new = Document(output)
    assert new.paragraphs[-1].text == old.paragraphs[-1].text
    change, = preview.changes
    assert [p.style.split()[1] for p in change.after] == ["본문","본문","서명","날짜"]
    assert [p.alignment for p in change.after] == ["JUSTIFY","JUSTIFY","RIGHT","RIGHT"]
    assert change.after[0].text.endswith("ends here.")
    first = new.archive.locations[a.id-1][1]
    assert first.get("pageBreak")==old.archive.locations[a.id-1][1].get("pageBreak")
    assert new.archive.locations[a.id+3][1].get("pageBreak")==old.archive.locations[b.id][1].get("pageBreak")
    prop = new.properties[first.get("paraPrIDRef")]
    assert int(next(prop.iter(layout.HC+"intent")).get("value"))>0
    assert prop.find(layout.HH+"breakSetting").get("breakLatinWord")=="BREAK_WORD"
    with pytest.raises(ValueError,match="전송하지"):
        prepare_preview(pdf,hwpx,tmp_path/"cancel.hwpx","원본처럼",layout="ai",
                        confirm_scope=lambda *_:False,client=object(),**args)

    class Client:
        def request(self,**kw):
            groups = json.loads(kw["prompt"])["groups"]
            assert len(groups)==4 and "Unrelated" not in kw["prompt"]
            result = [dict(group=g["group"],starts_with="",role=g["role"]) for g in groups]
            result[1]["role"] = "소제목"
            return json.dumps(dict(paragraphs=result,reply="ok")), True, "", {}, ""

    ai = prepare_preview(pdf,hwpx,tmp_path/"ai.hwpx","원본처럼",layout="ai",
                         confirm_scope=lambda span,_: span==f"{a.id}-{b.id}",client=Client(),**args)
    assert "소제목" in ai.changes[0].after[1].style
    assert [p.text for p in change.after]==[p.text for p in ai.changes[0].after]
    with pytest.raises(ValueError):
        layout.match(rows,old.paragraphs*2)


def test_indented_chinese_and_signature():
    from yeone_ocr.ai_document_edit import Paragraph
    rows = [(30,70,330,10,"第一句结束。"), (30,87,330,10,"第二句有很长的"),
            (10,104,230,10,"文字。"), (196,121,310,10,"作者署名"),
            (248,136,310,10,"1990年1月")]
    selected = [Paragraph(10, "s", "第一句結束. 第二句有很長的", "", "LEFT", True),
                Paragraph(11, "s", "文字. 作者署名1990年1月", "", "LEFT", True)]
    assert layout.structure(rows,selected)==[("본문","第一句結束."),("본문","第二句有很長的文字."),
                                             ("서명","作者署名"),("날짜","1990年1月")]


def test_output_punctuation_and_protected_text():
    before = "《本草》：甲,乙,   丙，丁。戊、己; 庚.辛, 1,000 12:30 3.14 〔疑: 甲，乙,丙〕"
    after = "『本草』: 甲, 乙, 丙, 丁. 戊·己; 庚. 辛, 1,000 12:30 3.14 〔疑: 甲，乙,丙〕"
    assert layout.output_punctuation(before) == after
    assert layout.output_punctuation(after) == after
    assert layout.output_punctuation("元素 曰 : 原文,『藥』") == "元素曰: 原文, 『藥』"


def test_book_punctuation_overrides_and_custom_rules(tmp_path):
    from types import SimpleNamespace
    from yeone_ocr.gui_ai_document_edit import _layout_options
    path = tmp_path / "book.pdf"
    rules = tmp_path / "punct.json"
    rules.write_text(json.dumps([{"find":"，","replace":"·"}]),encoding="utf8")
    app = SimpleNamespace(pdf=lambda: str(path),
                          v_punctuation=SimpleNamespace(get=lambda: False),
                          v_punctuation_rules=SimpleNamespace(get=lambda: str(rules)),
                          _book_conversion_rules={"hwpx_convert_punctuation":"on"})
    options = _layout_options(app,path)
    assert options["punctuation"]
    assert layout.output_punctuation("甲，乙、丙",options["punctuation_rules"])=="甲·乙、丙"
    app._hwpx_output_rules={"hwpx_original_text":True}
    assert not _layout_options(app,path)["punctuation"]
    app.v_punctuation.get=lambda: True
    other = tmp_path / "other.pdf"
    folder = tmp_path / "other_YeonE_OCR" / "작업자료"
    folder.mkdir(parents=True)
    (folder/"book_settings.json").write_text(json.dumps({"hwpx_convert_punctuation":"off"}),encoding="utf8")
    options = _layout_options(app,other)
    assert not options["original_text"] and not options["punctuation"]


@pytest.mark.parametrize("options, expected", [
    ({}, "本文, 甲, 乙. 丙"),
    ({"punctuation": False}, "本文,甲，乙。丙"),
    ({"original_text": True}, "本文,甲，乙。丙"),
    ({"punctuation_rules": [{"find": "，", "replace": "·"}]}, "本文, 甲·乙。丙"),
])
def test_layout_output_policy_roundtrip(tmp_path, monkeypatch, options, expected):
    pdf, hwpx = tmp_path/"book.pdf", tmp_path/"book.hwpx"
    with pymupdf.open() as f:
        f.new_page()
        f.save(pdf)
    with HwpxDocument.new() as f:
        f.add_paragraph("本文,甲，乙。丙")
        f.add_paragraph("外,部")
        f.save_to_path(hwpx)
    monkeypatch.setattr(layout, "lines", lambda page: [(10,20,300,12,"本文,甲，乙。丙")])
    monkeypatch.setattr(layout, "match", lambda rows,ps: tuple(p for p in ps if p.text.startswith("本文")))
    out = tmp_path/"out.hwpx"
    prepare_preview(pdf, hwpx, out, "PDF 원본 맞춤", pdf_pages="1", layout="local",
                    layout_options=options, client=object())
    edited, outside = Document(out).paragraphs[-2:]
    assert [edited.text, outside.text] == [expected, "外,部"]
    assert edited.alignment == "LEFT"
