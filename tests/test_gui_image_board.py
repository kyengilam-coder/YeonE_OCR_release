"""Verify image OCR selection, page arrangement and non-destructive saving offline."""

import queue
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pymupdf
from PIL import Image
from test_ops import _real_tk, gui_module


def _make_source(path, count=4):
    with pymupdf.open() as doc:
        for index in range(count):
            page = doc.new_page(width=90, height=140)
            page.insert_text((10, 30), str(index+1))
        doc.save(path)


def _stamp(path):
    info = path.stat()
    return (info.st_mtime_ns, info.st_size)


class ArrangeImages(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        with gui_module():
            from yeone_ocr import gui_image_board

            self.module = gui_image_board

    def test_bundle_preserves_original_text_and_input_order_across_restart(self):
        source = self.root / "사진.pdf"
        _make_source(source)
        previous = source.read_bytes()
        output = self.module._arranged_copy(source, [3, 1, 0], _stamp(source))
        self.assertEqual(source.read_bytes(), previous)
        self.assertNotEqual(output, source)
        self.assertEqual(output, self.module._arranged_copy(source, [3, 1, 0], _stamp(source)))
        self.assertNotEqual(output, self.module._arranged_copy(source, [1, 0, 3], _stamp(source)))
        with pymupdf.open(output) as doc:
            self.assertEqual([page.get_text().strip() for page in doc], ["4", "2", "1"])

    def test_same_length_replacement_never_reused_or_overwritten(self):
        source = self.root / "original.pdf"
        _make_source(source)
        output = self.module._arranged_copy(source, [2, 0], _stamp(source))
        output.write_bytes(self.module._arranged_copy(source, [0, 2], _stamp(source)).read_bytes())
        replacement = output.read_bytes()
        correct = self.module._arranged_copy(source, [2, 0], _stamp(source))
        self.assertNotEqual(correct, output)
        self.assertEqual(output.read_bytes(), replacement)
        with pymupdf.open(correct) as doc:
            self.assertEqual([page.get_text().strip() for page in doc], ["3", "1"])

    def test_multiframe_image_and_partial_range(self):
        source = self.root / "스캔.tiff"
        with Image.new("RGB", (45, 60), "red") as first, Image.new("RGB", (45, 60), "blue") as second:
            first.save(source, save_all=True, append_images=[second])
        output = self.module._arranged_copy(source, [1], _stamp(source))
        with pymupdf.open(output) as doc:
            self.assertEqual(len(doc), 1)
            self.assertEqual(doc[0].get_pixmap().pixel(5, 5), (0, 0, 255))
        with Image.open(source) as image:
            self.assertEqual(image.n_frames, 2)

    def test_order_failure_leaves_no_files_and_notifies_main_thread(self):
        source = self.root / "원본.pdf"
        _make_source(source)
        original = source.read_bytes()
        stamp = _stamp(source)
        for order, check in [([], stamp), ([-1], stamp), ([2, 2], stamp), ([4], stamp), ([0], (0, 0))]:
            with self.subTest(order=order), self.assertRaises(ValueError):
                self.module._arranged_copy(source, order, check)
        events = queue.Queue()
        with mock.patch.object(pymupdf.Document, "save", side_effect=OSError("disk full")):
            self.module._save_order(events, source, stamp, [3, 0], "", 0)
        item = events.get_nowait()
        self.assertEqual(item[:2], ("image_order", None))
        self.assertIn("disk full", item[2])
        self.assertEqual(list(self.root.iterdir()), [source])
        self.assertEqual(source.read_bytes(), original)

    def test_range_syntax(self):
        self.assertEqual(self.module._scope([0, 1, 3, 5, 6, 7, 8]), "1-2,4,6-9")
        self.assertEqual(self.module._scope([]), "")


class BoardTk(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = _real_tk()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def setUp(self):
        import tkinter as tk

        from yeone_ocr.gui_image_board import ImageBoard

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "사진.pdf"
        _make_source(self.path)
        self.variable = tk.StringVar(self.root, str(self.path))
        self.pages = tk.StringVar(self.root)
        self.app = SimpleNamespace(running=False, _active_input=2, _image_drop_enabled=True)
        self.board = ImageBoard(
            self.root,
            app=self.app,
            pages=self.pages,
            variable=self.variable,
            paste=mock.Mock(),
            open_source=mock.Mock(),
            height=228,
        )
        self.addCleanup(self.board.destroy)
        self.board.pack()
        self.draw()

    def draw(self):
        if self.board._pending is not None:
            self.board.after_cancel(self.board._pending)
        self.board._draw()

    def test_preview_is_independent_of_page_checks_and_scope_follows_both_directions(self):
        board = self.board
        board._choose(1)
        self.assertEqual(self.pages.get(), "")
        board._choose(1, True)
        board._choose(3, extend=True)
        self.assertEqual(self.pages.get(), "2-4")
        board._choose(2, True)
        self.assertEqual(self.pages.get(), "2,4")
        self.pages.set("1-2")
        self.assertEqual(board.grid_view.marked, {0, 1})
        self.pages.set("bad-input")
        self.assertEqual(board.grid_view.marked, set())
        self.assertIn("범위", board.summary.cget("text"))
        self.pages.set("")
        board.show_last_page()
        self.draw()
        self.assertEqual(board._page_index, 3)

    def test_busy_blocks_changes_and_replacing_source_hides_thumbnails(self):
        board = self.board
        self.app.running = True
        board.sync()
        self.assertTrue(board.edit_button.instate(["disabled"]))
        board._choose(1, True)
        board._edit()
        self.assertIsNone(board._sheet)
        self.assertEqual(self.pages.get(), "")
        self.variable.set("")
        self.draw()
        self.assertFalse(board.grid_view.winfo_manager())
        self.assertFalse(board.navigation.winfo_manager())

    def test_only_visible_rows_are_queued_for_hundreds_of_pages(self):
        grid = self.board.grid_view
        grid._cancel()
        grid.order, grid.cols = range(900), 4
        with (
            mock.patch.object(grid.cv, "winfo_ismapped", return_value=True),
            mock.patch.object(grid.cv, "winfo_height", return_value=grid.row * 2),
            mock.patch.object(grid.cv, "canvasy", side_effect=lambda y: grid.row * 40 + y),
            mock.patch.object(grid, "after", return_value=None) as scheduled,
        ):
            grid._paint()
        jobs = scheduled.call_args.args[-1]
        self.assertEqual([job[0] for job in jobs], list(range(160, 168)))

    def test_drag_requests_a_draft_and_checkbox_sets_ocr_range(self):
        grid = self.board.grid_view
        grid.cols = 2
        left = SimpleNamespace(x=12, y=14, state=0)
        right = SimpleNamespace(x=grid.cell + 50, y=14, state=0)
        with mock.patch.object(grid.cv, "winfo_height", return_value=grid.row * 2):
            grid._press(left)
            grid._release(left)
            self.assertEqual(self.pages.get(), "1")
            grid._press(left)
            grid._motion(right)
            grid._release(right)
        sheet = self.board._sheet
        self.assertEqual(sheet.order, [1, 0, 2, 3])
        sheet.destroy()
        self.assertIsNone(self.board._sheet)
        self.assertEqual(self.pages.get(), "1")

    def test_draft_moves_remove_undo_and_cancel_are_side_effect_free(self):
        board = self.board
        board._edit(0, 2)
        sheet = board._sheet
        self.addCleanup(sheet.destroy)
        self.assertEqual(sheet.order, [1, 2, 0, 3])
        sheet.remove.invoke()
        self.assertEqual(sheet.order, [1, 2, 3])
        sheet.undo.invoke()
        self.assertEqual(sheet.order, [1, 2, 0, 3])
        sheet.undo.invoke()
        self.assertEqual(sheet.order, [0, 1, 2, 3])
        self.assertTrue(sheet.save.instate(["disabled"]))
        self.assertEqual(self.variable.get(), str(self.path))
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_move_and_apply_maps_selected_originals_to_new_page_numbers(self):
        app, board = self.app, self.board
        app._set_running = mock.Mock()
        app.b_stop = app.b_stop2 = app.v_status = mock.Mock()
        app.q = queue.Queue()
        self.pages.set("1,3")
        board._edit(0, 2)
        sheet = board._sheet
        sheet.commit()
        app._worker.join(timeout=5)
        event, path, error, pages, focus = app.q.get_nowait()
        self.assertEqual(event, "image_order")
        self.assertIsNone(error)
        self.assertTrue(path.is_file())
        self.assertEqual((pages, focus), ("2-3", 2))
        self.assertEqual(self.variable.get(), str(self.path))
        def bundle_done(_kind, output, _error, _log):
            app._bundle_in_progress = False
            self.variable.set(str(output))

        app._bundle_msg = bundle_done
        app.pdf = self.variable.get
        app._remember_inputs = mock.Mock()
        with mock.patch("yeone_ocr.gui.write_config"):
            board.finish_order(path, error, pages, focus)
        self.draw()
        self.assertEqual(self.pages.get(), "2-3")
        self.assertEqual(board._page_index, 2)
        app._remember_inputs.assert_called_once()


if __name__ == "__main__":
    unittest.main()
