import json
from zipfile import ZipFile

from hwpx import HwpxDocument
import pymupdf
import pytest

from yeone_ocr.ai_document_edit import Document, prepare_preview, validate_plan
from yeone_ocr.ai_document_pages import read_hwpx_pages


def row(base, *pieces, alignment="keep"):
    return {"base": base, "style": "", "alignment": alignment, "page_break": "keep",
            "pieces": [{"id": n, "text": text} for n, text in pieces]}


def test_preview_saves_scoped_structural_edit_without_losing_character_style(tmp_path):
    source, pdf = tmp_path / "source.hwpx", tmp_path / "source.pdf"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("甘, 微溫. 李 杲 補而緩中.")
        char = doc.styles.ensure_run(color="#1F4FBF")
        doc.add_paragraph("『藥類法象』", char_pr_id_ref=char)
        doc.add_paragraph("範圍外")
        doc.save_to_path(source)
    with pymupdf.open() as original:
        original.new_page()
        original.save(pdf)
    document = Document(source)
    n = next(p.id for p in document.paragraphs if p.text.startswith("甘"))
    untouched = document.paragraphs[n + 1]
    original_data = source.read_bytes()
    plan = {"reply": "약성을 가운데 놓고 출전을 붙였습니다.", "warnings": [],
            "edits": [{"start": n, "end": n + 1, "rows": [
                row(n, (n, "甘, 微溫."), alignment="CENTER"),
                row(n, (n, "李 杲"), (0, "："), (n, "補而緩中."), (0, "   "), (n + 1, "")),
            ]}]}

    class Client:
        def request(self, **kwargs):
            prompt = json.loads(kwargs["prompt"])
            assert [p["id"] for p in prompt["editable_scope"]] == [n, n + 1]
            assert prompt["neighbor_context_only"] == []
            assert [p["pdf_page"] for p in prompt["reference_pdf"]] == [1]
            assert len(kwargs["images"]) == 1
            return json.dumps(plan), True, "stop", {}, "test"

    preview = prepare_preview(pdf, source, tmp_path / "preview.hwpx", "인삼 형식 예시",
                              pdf_pages="1", hwpx_paragraphs=f"{n}-{n+1}", client=Client())
    assert source.read_bytes() == original_data
    assert preview.changes[0].after[0].alignment == "CENTER"
    assert preview.changes[0].after[1].text == "李 杲：補而緩中.   『藥類法象』"
    assert not (tmp_path / "new.hwpx").exists()
    saved = preview.save(tmp_path / "new.hwpx")
    result = Document(saved)
    assert result.paragraphs[n + 1] == untouched
    with ZipFile(saved) as z:
        assert b'charPrIDRef="' + str(char).encode() + b'"><hp:t>' + "『藥類法象』".encode() in z.read(
            "Contents/section0.xml")
    with pytest.raises(FileExistsError):
        preview.save(saved)
    with pytest.raises(ValueError, match="원본과 다른"):
        preview.save(source)
    preview.path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="미리보기 파일이 바뀌었습니다"):
        preview.save(tmp_path / "other.hwpx")


def test_plan_rejects_ambiguous_or_protected_and_out_of_scope_pieces():
    from yeone_ocr.ai_document_edit import Paragraph
    paragraphs = (Paragraph(1, "s", "aaa", "", "LEFT", True),
                  Paragraph(2, "s", "bookmarked", "", "LEFT", False),
                  Paragraph(3, "s", "outside", "", "LEFT", True))
    for end, output in ((1, row(1, (1, "aa"))), (2, row(1, (1, ""))), (1, row(1, (3, "")))):
        plan = {"reply": "", "warnings": [], "edits": [{"start": 1, "end": end, "rows": [output]}]}
        with pytest.raises(ValueError):
            validate_plan(plan, paragraphs[:2], ())


def test_hwpx_page_index_tracks_page_breaks_and_original_paragraph_numbers(tmp_path):
    source = tmp_path / "pages.hwpx"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("첫째 쪽")
        second = doc.add_paragraph("둘째 쪽")
        second.element.set("pageBreak", "1")
        doc.add_paragraph("둘째 쪽의 다음 문단")
        doc.save_to_path(source)
    index = read_hwpx_pages(source)
    assert len(index.pages) == 2
    assert [r.text for r in index.pages[0] if r.text] == ["첫째 쪽"]
    assert [r.text for r in index.pages[1]] == ["둘째 쪽", "둘째 쪽의 다음 문단"]
    assert [r.paragraph for r in index.pages[1]] == [3, 4]


def test_cached_multi_column_reset_counts_a_page_only_after_last_column():
    from types import SimpleNamespace
    from lxml import etree
    from yeone_ocr.ai_document_edit import HP
    from yeone_ocr.ai_document_pages import _cached_layout

    rows = []
    for i, position in enumerate((0, 55000, 0, 53000, 0, 4000)):
        p = etree.Element(HP + "p")
        if i == 0:
            run = etree.SubElement(p, HP + "run")
            ctrl = etree.SubElement(run, HP + "ctrl")
            etree.SubElement(ctrl, HP + "colPr", colCount="2")
        cache = etree.SubElement(p, HP + "linesegarray")
        etree.SubElement(cache, HP + "lineseg", vertpos=str(position))
        rows.append(("section", p))
    assert _cached_layout(SimpleNamespace(archive=SimpleNamespace(locations=rows))) == (
        2, [(0,), (0,), (0,), (0,), (1,), (1,)])


def test_windows_prompt_preserves_committed_ime_characters():
    import sys
    if sys.platform != "win32":
        import pytest
        pytest.skip("Windows IME")
    import subprocess
    # Start with a fresh Tcl interpreter, isolated from other GUI fixtures.
    subprocess.run([sys.executable, "-c",
                    "from tests.test_ai_document_edit import _check_windows_prompt; _check_windows_prompt()"],
                   check=True, timeout=30)


def _check_windows_prompt():
    import tkinter as tk
    from yeone_ocr.windows_prompt import WindowsPrompt, send

    root = tk.Tk()
    root.withdraw()
    try:
        prompt = WindowsPrompt(root, lambda: None)
        text = "스타일과 문단 등을 편집해서 원본 pdf와 비슷하게 만들어줘. 人蔘"
        for character in text:
            # WM_IME_CHAR for committed CJK, WM_CHAR for Latin and spaces.
            send(prompt.handle, 0x286 if ord(character) > 127 else 0x102, ord(character), 0)
            root.update()
        assert prompt.get("1.0", "end-1c") == text
        prompt.delete("1.0", "end")
        prompt.insert("1.0", text + "\n" + text)
        assert prompt.get("1.0", "end-1c") == text + "\n" + text
    finally:
        root.destroy()
