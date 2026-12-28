"""실제 작업 편의: 이어서 읽을 책 목록, 절전 방지, 쪽 보기. 진짜 창이 필요한 시험은 화면이 없으면 건너뛰지 않고 돈다(xvfb)."""
import contextlib
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ops import _real_tk, gui_module

from yeone_ocr import power
from yeone_ocr.book_queue import BookQueue
from yeone_ocr.gui_page_view import BLANK, EMPTY, load_page, record_text, trimmed


def _record(*lines):
    return {"merged": {"regions": [{"paragraphs": [{"columns": [{"text": t} for t in lines]}]}]}}


class Queue(unittest.TestCase):
    def test_books_are_read_once_each_and_a_missing_one_is_reported(self):
        with tempfile.TemporaryDirectory() as td:
            a, b, c = (Path(td) / n for n in ("a.pdf", "b.pdf", "c.pdf"))
            a.touch(); c.touch()
            q = BookQueue()
            self.assertEqual(q.add([a, a, b, c, Path(td) / "x.png"], current=c), 2)       # 같은 책·읽는 책·PDF 아님은 빼고
            self.assertEqual(q.next(), str(a)); self.assertTrue(q.take(str(a)))
            q.note(a, "끝")
            self.assertIsNone(q.next())
            self.assertEqual(q.end(), ["· a.pdf: 끝", "· b.pdf: 파일을 찾을 수 없어 건너뜀"])
            self.assertEqual((q.label(), q.end(), q.active), ("", [], False))


class Awake(unittest.TestCase):
    def test_request_is_dropped_after_the_run_even_when_it_fails(self):
        asked = []
        with mock.patch.object(power, "_kernel_state", side_effect=lambda f: asked.append(f) or True):
            with self.assertRaises(RuntimeError), power.keep_awake():
                raise RuntimeError
        self.assertEqual(asked, [0x80000001, 0x80000000])

    def test_a_refusal_does_not_stop_the_run(self):
        with mock.patch.object(power, "_kernel_state", side_effect=OSError):
            with power.keep_awake() as held:
                self.assertFalse(held)


class Pages(unittest.TestCase):
    def test_text_picture_and_pages_not_read_yet(self):
        from PIL import Image, ImageDraw
        self.assertEqual(record_text(_record("가", " ", "나")), "가\n나")
        with tempfile.TemporaryDirectory() as td:
            work = Path(td)
            (work / "readings").mkdir(); (work / "pages").mkdir()
            page = Image.new("RGB", (1000, 1400), "white")
            ImageDraw.Draw(page).rectangle((400, 500, 600, 900), fill="black")
            page.save(work / "pages" / "p001.png")
            self.assertLess(trimmed(page).width, 320)                                    # 빈 여백을 덜어 낸다
            self.assertEqual(trimmed(Image.new("RGB", (900, 900), "white")).size, (900, 900))
            (work / "readings" / "p001.json").write_text(json.dumps(_record("글")), encoding="utf-8")
            (work / "readings" / "p002.json").write_text(json.dumps(_record()), encoding="utf-8")
            (work / "readings" / "p003.json").write_text("{깨짐", encoding="utf-8")
            picture, text = load_page(work / "없음.pdf", work, 1, (300, 200))
            self.assertEqual((picture.height, text), (200, "글"))
            self.assertEqual(load_page(work / "없음.pdf", work, 2, (300, 200)), (None, BLANK))
            self.assertEqual(load_page(work / "없음.pdf", work, 3, (300, 200)), (None, EMPTY))


class Window(unittest.TestCase):
    def setUp(self):
        import pymupdf
        _real_tk().destroy()                                                                  # 남겨 두면 다음 창의 변수가 이 창에 묶인다
        self.stack = contextlib.ExitStack(); self.addCleanup(self.stack.close)
        self.gui = self.stack.enter_context(gui_module())
        td = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        for target, name, value in ((self.gui, "write_config", mock.Mock()), (self.gui, "CONFIG_PATH", td / "config.json"),
                                    (self.gui, "missing_packages", lambda: []), (self.gui.App, "_fetch_fx", lambda app: None)):
            self.stack.enter_context(mock.patch.object(target, name, value))
        self.books = []
        for name in "가나다":
            with pymupdf.open() as doc:
                for _ in range(4):
                    doc.new_page(width=300, height=400).insert_text((60, 80), "text")
                doc.save(td / f"{name}.pdf")
            self.books.append(str(td / f"{name}.pdf"))
        self.app = self.gui.App(); self.addCleanup(self.app.destroy)
        self.app.select_tab(0); self.app._use_pdf(self.books[0])
        self.until(lambda: self.app._strip_pages and self.app._page_view._photo)

    def until(self, ready):
        end = time.monotonic() + 30                                                           # 느린 PC에서도 충분히
        while time.monotonic() < end:
            self.app.update(); self.app._poll()
            if ready():
                return
            time.sleep(.03)
        self.fail("기다리던 상태가 되지 않음")

    def finish(self, rc):
        self.app.tracker.command = "run"
        self.app._finish(rc, "한 번에 인식 (HWPX)")

    def test_view_follows_the_run_until_the_person_picks_a_page(self):
        app, view = self.app, self.app._page_view
        self.assertEqual(view.page, 1)
        app._set_running(True, "run")
        app._on_page(3, "done"); self.until(lambda: view.number.get() == "3")
        view.step(-1)
        app._on_page(4, "done"); app.update()
        self.assertEqual((view.page, view.follow.get()), (2, False))
        view.number.set("99"); view._typed()
        self.assertEqual((view.page, view.number.get()), (2, "2"))
        app._set_running(False)

    def test_books_follow_each_other_without_a_window_and_one_failure_does_not_stop_them(self):
        app, started = self.app, []
        app.add_to_queue(self.books[1:])

        def run():
            started.append(app.pdf()); app._set_running(True, "run")
        with mock.patch.object(app, "do_run", run), mock.patch.object(self.gui.messagebox, "showinfo") as told, \
                mock.patch.object(self.gui.messagebox, "showerror") as wrong, mock.patch.object(app, "after", lambda ms, f=None: f() if ms == 1200 else None):
            run(); self.finish(0)
            self.assertEqual(started, self.books[:2])
            self.finish(1)
            self.assertEqual(started, self.books)
            told.assert_not_called()
            self.finish(0)
        wrong.assert_not_called()
        told.assert_called_once()
        self.assertEqual([told.call_args.args[1].count(w) for w in ("가.pdf: 끝", "나.pdf: 오류", "다.pdf: 끝")], [1, 1, 1])

    def test_stop_keeps_the_waiting_books_but_does_not_start_them(self):
        app = self.app
        app.add_to_queue(self.books[1:])
        with mock.patch.object(app, "do_run") as run, mock.patch.object(self.gui.messagebox, "askyesno", return_value=False):
            app._set_running(True, "run"); self.finish(130)
            app.update()
        run.assert_not_called()
        self.assertEqual(app._books.waiting, self.books[1:])
        self.assertFalse(app._books.goes_on(self.books[2]))                              # 다른 책을 읽어도 저절로 시작하지 않고
        self.assertTrue(app._books.goes_on(self.books[0]))                               # 멈춘 책을 다시 읽으면 이어진다

    def run_queue(self, run, ends=(), **finish):
        """끝날 때마다 다음 책이 시작되는 이어 읽기. run(app)은 do_run 대신."""
        app, told = self.app, mock.Mock()
        self.stack.enter_context(mock.patch.object(app, "do_run", run))
        self.stack.enter_context(mock.patch.object(self.gui.messagebox, "showinfo", told))
        self.stack.enter_context(mock.patch.object(app, "after", lambda ms, f=None: f() if ms == 1200 else None))
        return told

    def test_a_book_without_settings_is_read_like_the_first_not_like_the_one_before(self):
        app, seen = self.app, []
        app.v_mode.set(self.gui.MODE_LABELS["vertical"])
        own = self.gui.work_dir_for(self.books[1]); own.mkdir(parents=True)
        (own / "book_settings.json").write_text(json.dumps({"mode": "horizontal_zh", "layout": "page"}), encoding="utf-8")

        def run():
            seen.append((Path(app.pdf()).stem, app.mode_key())); app._set_running(True, "run")
        self.run_queue(run); app.add_to_queue(self.books[1:])
        app._set_running(True, "run"); self.finish(0); self.finish(0)
        self.assertEqual(seen, [("나", "horizontal_zh"), ("다", "vertical")])

    def test_a_window_that_needs_an_answer_passes_the_book_over(self):
        app, started = self.app, []

        def run():
            if app.pdf() == self.books[1]:
                self.gui.messagebox.showerror("연어", "양식 파일이 없습니다")
            started.append(app.pdf()); app._set_running(True, "run")
        told = self.run_queue(run); app.add_to_queue(self.books[1:])
        real = self.gui.messagebox.showerror
        app._set_running(True, "run"); self.finish(0)
        self.assertEqual(started, [self.books[2]])
        with mock.patch.object(power, "call_attention") as call:
            self.finish(0)
        call.assert_called_once()
        self.assertIn("나.pdf: 시작하지 못함 — 양식 파일이 없습니다", told.call_args.args[1])
        self.assertIs(self.gui.messagebox.showerror, real)
        self.assertNotIn("wait_window", vars(app))

    def test_paid_calls_are_not_started_unasked(self):
        app = self.app
        app._books.active = True; app._plan_seq = 5
        with mock.patch("yeone_ocr.costplan.price_plan", return_value={}), mock.patch("yeone_ocr.costplan.format_plan", return_value="x"), \
                mock.patch("yeone_ocr.costplan.needs_confirm", return_value=True), mock.patch.object(self.gui, "CostDialog") as dialog:
            go = mock.Mock(); app._plan_done(5, "run", ("ok", {}), go)
        go.assert_not_called(); dialog.assert_not_called()

    def test_other_work_between_books_or_an_error_loses_no_book(self):
        app, later = self.app, []
        app.add_to_queue(self.books[1:])
        with mock.patch.object(app, "after", lambda ms, f=None: later.append(f) if ms == 1200 else None), mock.patch.object(app, "do_run"):
            app._set_running(True, "run"); self.finish(0)
            app.running = True; later.pop()(); app.running = False
            self.assertEqual((app._books.waiting, app._books.paused), (self.books[1:], True))
            app._books.paused = False; app._books.active = True
            with mock.patch.object(app, "_use_pdf", side_effect=PermissionError("config.json")):
                app._start_book("run", self.books[1])
        self.assertIn("PermissionError", app._books.finished[-1][1])
        self.assertEqual(app._books.waiting, self.books[2:])

    def test_an_image_run_or_an_update_does_not_touch_the_books(self):
        app = self.app
        app.add_to_queue(self.books[1:])
        with mock.patch.object(app, "_use_pdf") as opened:
            app._last_ocr_tab = 2; app._set_running(True, "run"); self.finish(0); app.update()
            opened.assert_not_called()
        app._last_ocr_tab = 0; app._books.active = True; app._update_pending = object()
        with mock.patch.object(self.gui, "UpdateDialog") as dialog:
            app._offer_update()
        dialog.assert_not_called()

    def test_the_list_is_kept_but_waits_to_be_asked(self):
        self.app.add_to_queue(self.books[1:])
        self.assertEqual(self.app.cfg["book_queue"], self.books[1:])
        self.assertTrue(BookQueue(self.app.cfg["book_queue"]).paused)
        with mock.patch.object(self.app, "do_run") as run:
            self.app._books.paused = True; self.app.resume_queue()
        run.assert_called_once()
        self.assertEqual((self.app.pdf(), self.app._books.waiting), (self.books[1], self.books[2:]))

    def test_books_the_limit_left_go_back_to_the_list(self):
        from yeone_ocr import subscriptions
        app = self.app
        app._books.active = True
        with mock.patch.object(subscriptions, "rest_left", return_value=9000.0):
            self.assertIn("한도", app._limit_note("끝", True))
        app._books.end()
        self.assertEqual((app._books.waiting, app._books.paused), ([self.books[0]], True))

    def test_view_shows_a_page_with_open_questions_and_the_one_being_looked_at(self):
        app, view = self.app, self.app._page_view
        app._set_running(True, "run")
        app._on_page(2, "review_pending"); self.until(lambda: view.number.get() == "2")
        view.pick(3); app.update()
        with mock.patch.object(view, "show") as show:
            app._on_page(4, "done"); app._on_page(3, "engine_issue")
            self.until(lambda: show.called)
        self.assertEqual({call.args for call in show.call_args_list}, {(3,)})     # drawn again at times, never page 4
        app._set_running(False)

    def test_pages_that_look_wrong_are_offered_and_only_they_are_read(self):
        from yeone_ocr import gui_reread
        app = self.app
        for found, text in (([2, 3], "2-3"), ([], "4")):
            with mock.patch.object(gui_reread, "broken_pages", return_value=found):
                window = gui_reread.open_dialog(app, 4)
            self.assertEqual(window.value.get(), text)
            with mock.patch.object(app, "start") as start, mock.patch.object(app, "_prepare_env", return_value=True), \
                    mock.patch.object(gui_reread.messagebox, "showerror") as wrong:
                window.value.set("쪽"); window.run()
                self.assertTrue(wrong.called and not start.called)
                window.value.set("2, 3-4"); window.run()
            argv = start.call_args.args[0]
            self.assertEqual((argv[:2], argv[-3:]), (["run", self.books[0]], ["--pages", "2,3-4", "--reread"]))
            from yeone_ocr.cli import build_parser
            self.assertTrue(build_parser().parse_args(argv).reread)
        app._set_running(True, "run")
        self.assertIsNone(gui_reread.open_dialog(app, 4))
        app._set_running(False)

    def test_quick_way_says_so_and_changes_to_the_accurate_one(self):
        app = self.app
        app.v_ocr_strategy.set(self.gui.OCR_STRATEGY_LABELS["local-fast-review"]); app._sync_run_card()
        self.assertEqual(app._quick_note.winfo_manager(), "pack")
        app.use_accurate_reading(); app._sync_run_card()
        self.assertEqual((app._ocr_strategy(), app._quick_note.winfo_manager()), ("local-first", ""))


if __name__ == "__main__":
    unittest.main()
