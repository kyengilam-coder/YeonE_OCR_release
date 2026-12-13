"""Windows editor regression test with a local PDF and an offline provider."""
from pathlib import Path
import subprocess
import sys
import time

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Requires the native Windows input field")
def test_range_preview_save_and_followup_input(tmp_path):
    subprocess.run([sys.executable, "-c", "import sys; from tests.test_reflow_range_gui import run; "
                    "run(sys.argv[1])", str(tmp_path)], check=True, timeout=60)


def run(directory):
    import tkinter as tk
    from tests.test_reflow_range import book, FakeAI
    from yeone_ocr import subscriptions
    from yeone_ocr.ai_document_edit import Document
    from yeone_ocr.gui_ai_document_edit import AIDocumentEditor, filedialog, messagebox

    pdf, source, out, _ = book(Path(directory))
    client = FakeAI()
    subscriptions.client = lambda *_: client
    subscriptions.model = lambda *_: "offline"
    confirmations = []
    messagebox.askyesno = lambda _, msg, **kw: confirmations.append(msg) or True
    filedialog.asksaveasfilename = lambda **kw: str(out)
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
        editor.scope_mode.set("pdf")
        editor._scope_changed()
        editor.page_range.set("")
        editor.match_button.invoke()
        assert not editor.busy and not editor.preview
        editor.page_range.set("1-2")
        editor.match_button.invoke()
        wait(lambda: not editor.busy)
        assert not client.calls and not confirmations
        assert editor.preview and set(editor.preview_marks) == {1, 2}
        assert "128. 青芝" in editor.after_edit.get("1.0", "end")
        assert editor.after_edit.tag_ranges("문단 약물 left 강조")
        editor.instruction.insert("1.0", "원본 PDF에 맞춰 약명과 주해를 정리해 줘.")
        editor.send_button.invoke()
        editor.instruction.insert("1.0", "다음 지시문은 유지")
        wait(lambda: not editor.busy)
        assert len(confirmations) == 1 and len(client.calls) == 2
        assert not editor.last_failed and editor.save_button.instate(["!disabled"])
        assert editor.instruction.get("1.0", "end-1c") == "다음 지시문은 유지"
        editor.save_button.invoke()
        assert Document(out).paragraphs == Document(editor.preview.path).paragraphs
        wait(lambda: editor.hwpx_index)
    finally:
        editor._close()
        root.destroy()
