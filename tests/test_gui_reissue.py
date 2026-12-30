"""The window that makes the documents of a finished reading again, and several books one after another. No model is asked."""
import subprocess
import sys
import time
from pathlib import Path
from tkinter import TclError
from unittest.mock import Mock

import pymupdf
import pytest

from tests._hwpx_fixtures import rec, text_region
from yeone_ocr import cli, gui, gui_reissue as reissue
from yeone_ocr.state import Work


def test_window_and_several_books(tmp_path):
    run = subprocess.run([sys.executable, "-c", "from tests.test_gui_reissue import exercise, Path, sys; exercise(Path(sys.argv[1]))", str(tmp_path)], timeout=90)
    if run.returncode == 77:
        pytest.skip("Tk needs a graphical display")
    run.check_returncode()


def exercise(tmp_path):
    with pytest.MonkeyPatch.context() as patch:
        _exercise(tmp_path, patch)


def _exercise(tmp_path, patch):
    patch.setattr(gui, "CONFIG_PATH", tmp_path / "config.json")
    patch.setattr(gui.App, "check_updates", lambda *a, **k: None)
    patch.setattr(gui.App, "_fetch_fx", lambda self: None)
    patch.setattr(gui, "missing_packages", lambda: [])
    shown = Mock()
    patch.setattr(reissue.messagebox, "showinfo", shown)
    try:
        app = gui.App()
    except TclError as exc:
        if "display" not in str(exc):
            raise
        sys.exit(77)
    books = []
    for k in range(3):
        path = tmp_path / f"책{k}.pdf"
        with pymupdf.open() as doc:
            for _ in range(4):
                doc.new_page(width=300, height=400)
            doc.save(path)
        books.append(str(path))

    def read(path, pages):
        work = Work(path, gui.work_dir_for(path))
        for n in pages:
            work.save_record(n, {**rec(n, [text_region("body", ["읽은 글입니다."])]), "version": "1.2.63"})

    def settled(dialog):
        until = time.time() + 20
        while dialog.found is None and time.time() < until:
            app.update(); time.sleep(.02)
        return dialog.found

    def made():
        parsed = cli.build_parser().parse_args(app.start.call_args.args[0])
        return app.start.call_args.args[0], parsed
    try:
        app.start = Mock()
        read(books[0], (1, 2, 3))
        app._use_pdf(books[0])

        dialog = reissue.open_dialog(app, "both")                            # both, the new typesetting, one list of bookmarks
        assert settled(dialog)["read"] == 3 and "1.2.63" in dialog.state.cget("text") and "1쪽은" in dialog.state.cget("text")
        dialog.submit()
        args, parsed = made()
        assert args[0] == "build" and parsed.reuse_records and parsed.textlayer_pdf and parsed.hwpx_publication and parsed.bookmarks == "auto"

        app.v_pages.set("4"); app.v_layout.set(gui.LAYOUT_LABELS["source"])
        dialog = reissue.open_dialog(app)                                    # a page that was not read; a setting without the typesetting
        settled(dialog)
        assert str(dialog.b_make.cget("state")) == "disabled" and dialog.reason
        dialog.whole.set(True); dialog.fresh.set(True); dialog.ai.set(False); dialog.refresh()
        assert str(dialog.b_make.cget("state")) == "normal"
        dialog.submit()
        args, parsed = made()
        assert parsed.layout == "flow" and parsed.hwpx_publication and not parsed.pages and "--hwpx-editor-ai" not in args and not parsed.textlayer_pdf
        assert app.layout_key() == "source"                                  # the book's own setting is left alone
        app.v_pages.set("")

        dialog = reissue.open_dialog(app, "pdf")
        settled(dialog)
        dialog.bookmarks.set(dialog._policies["new"])
        dialog.submit()
        args, parsed = made()
        assert args[0] == "textlayer" and parsed.bookmarks == "new" and app.cfg["pdf_bookmarks"] == "new"

        with pymupdf.open(books[0]) as doc:                                  # another file than the one that was read
            doc.set_toc([[1, "가", 1]]); doc.save(tmp_path / "new.pdf")
        Path(books[0]).unlink(); (tmp_path / "new.pdf").rename(books[0])
        dialog = reissue.open_dialog(app)
        assert not settled(dialog)["same"] and str(dialog.b_make.cget("state")) == "disabled" and "다릅니다" in dialog.state.cget("text")
        dialog.destroy()

        read(books[2], (1,))
        layouts = []
        app.v_layout.set(gui.LAYOUT_LABELS["flow"])
        read(books[1], ())
        started = []

        def start(args, label, **_k):
            started.append(Path(args[1]).name); layouts.append(app.layout_key())
            app.v_layout.set(gui.LAYOUT_LABELS["source"])                    # what this book does must not reach the next
            app.running = True
            app.after(30, lambda: (setattr(app, "running", False), reissue.finished(app, "ok", "완료")))
        app.start = start
        reissue.start_many(app, [books[1], books[2], str(tmp_path / "없음.pdf")], reissue.Choice("both", fresh=True))
        until = time.time() + 20
        while vars(app).get("_reissue") and time.time() < until:
            app.update(); time.sleep(.02)
        told = shown.call_args.args[1]
        assert layouts == ["flow"]
        assert started == ["책2.pdf"] and "책1.pdf: 판독 기록이 없어" in told and "책2.pdf: 완료" in told and "없음.pdf: 파일을" in told
        assert app.pdf() == books[0]                                         # back to the book that was open
        assert not reissue.finished(app, "ok", "완료")
    finally:
        app.destroy()
