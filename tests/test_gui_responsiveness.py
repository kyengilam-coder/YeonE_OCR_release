"""No real network, OCR or user settings. Exercise the same callbacks as Tk."""
from queue import Queue
from types import SimpleNamespace
from unittest.mock import Mock, patch

from yeone_ocr import gui, gui_bookmark_search, gui_events
from yeone_ocr.collate import reading, zh
from yeone_ocr.collate.sections import normalize_name
from yeone_ocr.progress import Tracker


def _app():
    return SimpleNamespace(
        q=Queue(), _poll=Mock(), _offer_update=Mock(), after=Mock(), _append=Mock(), _finish=Mock(),
        _set_running=Mock(), v_status=Mock(), running=False, _closing=False, destroy=Mock(),
        save_settings=Mock(), _bar_value=Mock(return_value=0), progress=Mock(), v_prog=Mock(),
        tracker=Tracker("run"), _calls_live=True, _worker=Mock(), _close_when_idle=Mock(),
    )


def test_paint_failure_cannot_swallow_completion():
    app = _app()
    app._append.side_effect = gui.tk.TclError("synthetic paint error")
    app.q.put(("log", "example"))
    app.q.put(("done", 0, "complete"))
    with patch.object(gui_events, "BUDGET", 2):
        gui.App._poll(app)
    app._finish.assert_called_once_with(0, "complete")
    app.after.assert_called_once_with(100, app._poll)


def test_completion_failure_unlocks_without_repeating_writes():
    app = _app()
    app._finish.side_effect = OSError("synthetic result error")
    app.q.put(("done", 0, "task"))
    gui.App._poll(app)
    app._set_running.assert_called_once_with(False)
    app._finish.assert_called_once()
    app.after.assert_called_once()
    assert "완료 처리 오류" in app.v_status.set.call_args.args[0]


def test_burst_preserves_logs_call_totals_and_stage_boundaries():
    app = _app()
    app.running = True
    app.q.put(("progress", "prepare", 0, 1, 0))
    for i in range(1, 51):
        app.q.put(("log", f"{i}쪽\n"))
        app.q.put(("progress", "read", i, 50, i))
    app.q.put(("progress", "check", 0, 2, 54))
    with patch.object(gui_events, "BUDGET", 2), patch.object(gui.App, "_sync_progress") as paint, \
            patch.object(gui.App, "_sync_run_slot"), patch.object(gui.App, "_sync_ledger"), \
            patch.object(gui.App, "_call_count", return_value=54):
        gui.App._poll(app)
    app._append.assert_called_once_with("".join(f"{i}쪽\n" for i in range(1, 51)))
    assert app._calls_used == 54 and app._calls_by_stage["read"] == 53
    assert app._seen["read"] == (50, 50)
    paint.assert_called_once()


def test_queued_work_yields_without_losing_order():
    app = _app()
    for n in range(5):
        app.q.put(("log", str(n)))
    with patch.object(gui_events, "MAX_ITEMS", 2), patch.object(gui_events, "BUDGET", 2):
        gui.App._poll(app)
        assert app.q.qsize() == 3
        app.after.assert_called_once_with(8, app._poll)
        gui.App._poll(app)
        gui.App._poll(app)
    assert [c.args[0] for c in app._append.call_args_list] == ["01", "23", "4"]


def test_shutdown_keeps_waiting_on_repeated_close_and_slow_writer():
    app = _app()
    app.running = app._closing = app._shutdown_wait = True
    app._worker.is_alive.return_value = True
    app._closing_since = -100
    gui.App.on_close(app)
    gui.App._close_when_idle(app)
    app.after.assert_called_once_with(200, app._close_when_idle)
    app.destroy.assert_not_called()
    app._worker.is_alive.return_value = False
    gui.App._close_when_idle(app)
    app.save_settings.assert_called_once_with(quiet=True)
    app.destroy.assert_called_once()


def test_index_search_matches_original_unicode_and_reading_rules():
    rows = [{"name": "人蔘", "pdf": "人參", "aliases": ["別名"]},
            {"name": "三稜", "pdf": "三棱"}, {"name": "白芍藥", "pdf": "白芍药"}]
    keys = gui_bookmark_search.build_index(rows)
    for raw in ["", "인삼", "삼능", "삼릉", "별명", "別名", "白芍", "白작약", "사과"]:
        q = zh.compare_key(normalize_name(raw))
        expected = [
            i for i, row in enumerate(rows) if not q or any(
                q in zh.compare_key(normalize_name(n)) or reading.matches(n, raw)
                for n in (row["name"], row["pdf"], *row.get("aliases", ()))
            )
        ]
        assert list(gui_bookmark_search.matching(keys, raw)) == expected


def test_long_index_only_runs_latest_filter():
    app = _app()
    app.ctable = Mock()
    app.ctable.selection.return_value = ()
    app.collate_rows = [{}] * 300
    app.v_find = Mock()
    app.v_find.get.return_value = "인삼"
    app.after_cancel = Mock()
    gui_bookmark_search.search(app)
    gui_bookmark_search.search(app)
    app.after_cancel.assert_called_once_with(app.after.return_value)
    assert app.after.call_count == 2
    assert app.after.call_args.args[0] == 140


def test_ai_preview_failure_cancels_pending_approval_and_continues_polling():
    from threading import Event

    from yeone_ocr.gui_ai_document_edit import AIDocumentEditor
    editor = SimpleNamespace(events=Queue(), stop=Event(), status=Mock(), after=Mock(), _poll=Mock(),
                             winfo_exists=Mock(return_value=True))
    reply = Queue()
    editor.events.put(("confirm", ("1", "AI 편집 설계", "test", reply)))
    with patch("yeone_ocr.gui_ai_document_edit.messagebox.askyesno", side_effect=gui.tk.TclError()):
        AIDocumentEditor._poll(editor)
    assert reply.get_nowait() is False
    assert editor.stop.is_set()
    editor.after.assert_called_once()


def test_close_cannot_discard_unsaved_preview_without_consent():
    from yeone_ocr.gui_ai_document_edit import AIDocumentEditor
    editor = SimpleNamespace(busy=False, _unsaved=True, work=Mock(), destroy=Mock())
    editor._may_discard = lambda: AIDocumentEditor._may_discard(editor)
    with patch("yeone_ocr.gui_ai_document_edit.messagebox.askyesno", return_value=False):
        assert not AIDocumentEditor._close(editor)
    editor.work.cleanup.assert_not_called()
    editor.destroy.assert_not_called()


def test_scope_change_clears_old_hit_targets_before_delayed_count(tmp_path):
    from yeone_ocr.gui_counts import request

    app = SimpleNamespace(_cards_ready=True, pdf=lambda: "book.pdf", work=lambda: tmp_path,
                          v_pages=Mock(), v_force=Mock(), after=Mock(), after_cancel=Mock(),
                          _counts_key=("book.pdf", "2-3", False), _counts_seq=7, _counts={"target": 2},
                          _strip_pages=[2, 3], _strip_marks={2: "done"}, _strip_cells=(1, [(0, 12, 0, 1)]))
    app.v_pages.get.return_value = ""
    app.v_force.get.return_value = False
    request(app)
    assert app._counts is None and app._strip_pages == [] and app._strip_marks == {}
    assert gui.App._strip_at(app, 4) is None
    app.after.assert_called_once()
    gui.App._pagemap_done(app, 7, {"pages": [2, 3]})
    assert app._strip_pages == []  # The earlier worker finished after the scope changed.


def test_page_scan_visits_pdf_and_reading_directory_only_once(tmp_path):
    from threading import Event

    from yeone_ocr.gui_counts import scan
    outbox, stop = Queue(), Event()
    with patch("yeone_ocr.state.target_pages", return_value=list(range(1, 601))) as targets, \
            patch("yeone_ocr.gui_run_start.recorded_pages", return_value=[1, 2, 3, 600, 601]) as saved:
        scan(outbox, 1, ("book.pdf", "2-4", False), tmp_path, stop)
        assert outbox.get_nowait() == ("counts", 1, {"target": 3, "records": 2, "to_read": 1})
        assert outbox.get_nowait()[2]["coverage"] == ("book.pdf", 600, {1, 2, 3, 600})
        stop.set()
        scan(outbox, 2, ("book.pdf", "2-4", False), tmp_path, stop)
        assert outbox.empty()
        targets.assert_called_once()
        saved.assert_called_once()
