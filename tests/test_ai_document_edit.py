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


def test_text_spans_keep_inline_controls_and_tails():
    from lxml import etree
    from yeone_ocr.ai_document_edit import HP, _append_text

    node = etree.Element(HP + "t")
    source = etree.Element(HP + "tab", width="1800", leader="2")
    source.tail = "기존 꼬리"
    prefix = "藥典𤣩 " * 1024
    _append_text(node, [*prefix, source, *"문단 뒤", "\n", "\t", *"끝"])
    assert node.text == prefix
    assert [v.tag for v in node] == [HP+"tab", HP+"lineBreak", HP+"tab"]
    assert node[0].attrib == source.attrib and node[0].tail == "문단 뒤"
    assert node[1].tail is None and node[2].tail == "끝"
    assert node[2].get("width") == "4000"
    assert source.tail == "기존 꼬리" and source.getparent() is None


@pytest.mark.parametrize("text", ["", "같은 글꼴 𤣩" * 300, "\t제목\t\n본문\n", "쪽 끝\t"])
def test_uniform_run_matches_character_mapping(tmp_path, text):
    from lxml import etree

    source = tmp_path / "text.hwpx"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("본문")
        doc.save_to_path(source)
    document = Document(source)
    i = next(p.id for p in document.paragraphs if p.text == "본문")
    plan = row(i, (0, text[:2]), (0, text[2:]))
    fast = document.render_row(plan, {}, set())
    plan["_bold"] = ("1", [])  # force the per-character path without adding bold text
    mapped = document.render_row(plan, {}, set())
    assert etree.tostring(fast) == etree.tostring(mapped)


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
        from yeone_ocr import windows_prompt as win
        post = win.function(win.user, "PostMessageW", win.w.BOOL, win.w.HWND,
                            win.w.UINT, win.w.WPARAM, win.w.LPARAM)
        actions = []
        prompt.tk_focusNext = lambda: actions.append("next")
        prompt.tk_focusPrev = lambda: actions.append("prev")
        for shift in (False, True):
            win.key_state = lambda key: -1 if shift and key == 0x10 else 0
            assert post(prompt.handle, 0x102, 9, 0)
            root.after(150, root.quit)
            root.mainloop()
        assert actions == ["next", "prev"]
        assert prompt.get("1.0", "end-1c") == text + "\n" + text
    finally:
        root.destroy()

def test_repeated_piece_uses_original_character_offsets_and_rejects_ambiguity():
    from yeone_ocr.ai_document_edit import Paragraph
    source = Paragraph(209, "s", "책명서문책명목차책명", "", "LEFT", True)
    edit = {"start": 209, "end": 209,
            "rows": [row(209, (209, part)) for part in ("책명", "서문", "책명", "목차", "책명")]}
    plan = {"reply": "", "warnings": [], "edits": [edit]}
    checked = validate_plan(plan, [source], ())
    pieces = [r["pieces"][0] for r in checked["edits"][0]["rows"]]
    assert [p["_offset"] for p in pieces] == [0, 2, 4, 6, 8]
    edit["rows"] = [row(209, (209, "책명"))]
    with pytest.raises(ValueError, match="반복"):
        validate_plan(plan, [source], ())
    plan["edits"].append(edit)
    with pytest.raises(ValueError, match="범위"):
        validate_plan(plan, [source], (), keep_unmatched=True)


def test_repeated_mismatch_preserves_other_batches_and_original_text(tmp_path, monkeypatch):
    from yeone_ocr import ai_document_edit
    monkeypatch.setattr(ai_document_edit, "PARAGRAPH_LIMIT", 2)
    source = tmp_path / "book.hwpx"
    pdf = tmp_path / "book.pdf"
    with HwpxDocument.new() as doc:
        for text in ("첫째", "둘째", "책명 하나 책명 둘", "넷째", "마지막"):
            doc.add_paragraph(text)
        doc.save_to_path(source)
    with pymupdf.open() as original:
        original.new_page()
        original.save(pdf)
    before = Document(source)
    start = next(p.id for p in before.paragraphs if p.text == "첫째")
    calls, streamed = [], []

    class Client:
        def request(self, **kwargs):
            prompt = json.loads(kwargs["prompt"])
            batch = prompt["editable_scope"]
            if batch[0]["id"] > start:
                assert streamed[0][0].start == start
            calls.append(batch[0]["id"])
            edits = []
            for paragraph in batch:
                n = paragraph["id"]
                piece = "책명" if n == start + 2 else ""
                edits.append({"start": n, "end": n, "rows": [row(n, (n, piece), alignment="CENTER")]})
            return json.dumps({"reply": "", "warnings": [], "edits": edits}), True, "", {}, "test"

    preview = prepare_preview(pdf, source, tmp_path / "draft.hwpx", "모든 제목을 가운데 정렬", on_batch=streamed.append,
                              client=Client(), hwpx_paragraphs=f"{start}-{start + 4}")
    assert calls == [start, start + 2, start + 2, start + 4]
    assert tuple(c for chunk in streamed for c in chunk) == preview.changes
    assert preview.skipped_edits == 1
    assert any(f"{start + 2}번" in note for note in preview.warnings)
    result = Document(preview.save(tmp_path / "saved.hwpx"))
    assert [p.text for p in result.paragraphs] == [p.text for p in before.paragraphs]
    assert result.paragraphs[start + 1] == before.paragraphs[start + 1]
    assert all(result.paragraphs[start - 1 + i].alignment == "CENTER" for i in (0, 1, 3, 4))

    local = prepare_preview(pdf, source, tmp_path / "local.hwpx", "가운데 정렬",
                            hwpx_paragraphs=str(start), client=object())
    assert len(local.changes) == 1
    assert local.changes[0].after[0].alignment == "CENTER"
    assert local.changes[0].after[0].text == "첫째"


def test_editor_shows_first_batch_before_save(tmp_path):
    import subprocess
    import sys
    if sys.platform != "win32":
        pytest.skip("Windows editor")
    subprocess.run([sys.executable, "-c",
                    "from tests.test_ai_document_edit import _check_stream; _check_stream()",
                    str(tmp_path)], check=True, timeout=60)


def _check_stream():
    import sys
    import time
    import tkinter as tk
    from pathlib import Path
    from threading import Event
    from yeone_ocr import ai_document_edit as edit
    from yeone_ocr.gui_ai_document_edit import AIDocumentEditor

    directory = Path(sys.argv[1])
    source, pdf = directory / "test.hwpx", directory / "test.pdf"
    with HwpxDocument.new() as doc:
        doc.add_paragraph("첫 번째")
        doc.add_paragraph("두 번째")
        doc.save_to_path(source)
    with pymupdf.open() as original:
        original.new_page()
        original.save(pdf)

    release = Event()
    edit.PARAGRAPH_LIMIT = 1

    class Client:
        def request(self, **kwargs):
            paragraph, = json.loads(kwargs["prompt"])["editable_scope"]
            n = paragraph["id"]
            if paragraph["text"] == "두 번째":
                assert release.wait(15)
            result = {"reply": "", "warnings": [], "edits": [
                {"start": n, "end": n, "rows": [row(n, (n, ""), alignment="RIGHT")]}]}
            return json.dumps(result), True, "", {}, "test"

    from yeone_ocr import subscriptions
    subscriptions.client = lambda provider: Client()
    subscriptions.model = lambda provider: "offline"
    root = tk.Tk()
    root.withdraw()
    editor = AIDocumentEditor(root, pdf=pdf, hwpx=source)

    def wait(check):
        deadline = time.monotonic() + 15
        while not check():
            assert time.monotonic() < deadline, editor.status.get()
            editor.after(30, editor.quit)
            editor.mainloop()

    try:
        wait(lambda: editor.hwpx_index)
        assert editor._scope()[0] == "1" and editor._scope()[1]
        editor.scope_mode.set("custom")
        editor._scope_changed()
        editor.paragraph_range.set("")
        with pytest.raises(ValueError):
            editor._scope()
        editor.scope_mode.set("all")
        editor._scope_changed()
        assert editor._scope() == ("", "")
        editor.instruction.insert("1.0", "두 문단 모두 오른쪽 정렬해줘")
        # Post into the native message loop. SendMessage from a Tk callback
        # alone cannot reproduce the lost thread state in 1.2.74.
        from yeone_ocr import windows_prompt as win
        post = win.function(win.user, "PostMessageW", win.w.BOOL, win.w.HWND,
                            win.w.UINT, win.w.WPARAM, win.w.LPARAM)
        win.key_state = lambda key: -1 if key == 0x11 else 0
        assert post(editor.instruction.handle, 0x102, 10, 0)
        wait(lambda: editor.busy)
        assert editor.tabs.select() == str(editor.after_edit)
        wait(lambda: editor.stream_count == 1)
        assert "첫 번째" in editor.after_edit.get("1.0", "end")
        assert editor.busy and editor.save_button.instate(["disabled"])
        release.set()
        wait(lambda: not editor.busy)
        assert editor.stream_count == 2 and editor.save_button.instate(["!disabled"])
        assert editor.after_edit.get("1.0", "end").count("두 번째") == 1
    finally:
        release.set()
        root.destroy()
