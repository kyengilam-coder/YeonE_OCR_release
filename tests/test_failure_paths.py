"""Things that go wrong around the window and the document: settings that cannot be read or written, a field with
no number in it, two rules for one place, characters no XML file can hold."""
import contextlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

from test_gui_settings_merge import Var, fake_app
from test_ops import gui_module


class SettingsFile(unittest.TestCase):
    def setUp(self):
        self.stack = contextlib.ExitStack(); self.addCleanup(self.stack.close)
        self.gui = self.stack.enter_context(gui_module())
        self.path = Path(self.stack.enter_context(tempfile.TemporaryDirectory())) / "config.json"
        self.stack.enter_context(mock.patch.object(self.gui, "CONFIG_PATH", self.path))

    def test_a_file_saved_with_a_bom_is_read(self):
        self.path.write_text(json.dumps({"api_key": "kept", "layout": "flow"}), encoding="utf-8-sig")
        self.assertEqual(self.gui.load_config()["api_key"], "kept")

    def test_a_damaged_file_is_kept_beside_the_new_one(self):
        self.path.write_text('{"api_key": "kept", ', encoding="utf-8")
        self.assertEqual(self.gui.load_config()["api_key"], self.gui.DEFAULTS["api_key"])
        self.assertIn("kept", (self.path.parent / "config.json.broken").read_text(encoding="utf-8"))

    def test_a_file_that_cannot_be_read_now_is_not_replaced(self):
        self.gui.save_config(dict(self.gui.DEFAULTS, punctuation_rules="C:/규칙.json", api_key="kept"))
        app = fake_app(self.gui, self.gui.load_config())
        before, real = self.path.read_bytes(), Path.read_bytes

        def locked(path):
            if path == self.path:
                raise PermissionError(13, "locked")
            return real(path)
        with mock.patch.object(Path, "read_bytes", locked), mock.patch.object(self.gui.time, "sleep"):
            with self.assertRaises(PermissionError):
                self.gui.write_config(app)
        self.assertEqual(self.path.read_bytes(), before)

    def test_a_short_lock_does_not_lose_the_save(self):
        real, failures = self.gui.os.replace, [PermissionError(13, "locked")] * 2

        def replace(*args):
            if failures:
                raise failures.pop()
            return real(*args)
        with mock.patch.object(self.gui.os, "replace", replace), mock.patch.object(self.gui.time, "sleep"):
            self.gui.save_config({"api_key": "new"})
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["api_key"], "new")

    def test_a_field_without_a_number_keeps_the_saved_one(self):
        app = fake_app(self.gui, dict(self.gui.DEFAULTS, workers=6, checkpoint=20, chunk_lines=8),
                       workers="8장", ckpt="", chunk="여덟")
        self.gui.App.save_settings(app, quiet=True)
        self.assertEqual((app.cfg["workers"], app.cfg["checkpoint"], app.cfg["chunk_lines"]), (6, 20, 8))
        self.assertEqual((app.v_workers.get(), app.v_chunk.get()), ("6", "8"))
        self.assertEqual(self.gui.whole_number(Var(" 12 "), 8, 1, 64), 12)

    def test_the_window_closes_although_the_settings_cannot_be_saved(self):
        app = SimpleNamespace(running=False, destroy=mock.Mock(),
                              save_settings=mock.Mock(side_effect=PermissionError(13, "locked")))
        with mock.patch.object(self.gui.messagebox, "showwarning") as warn:
            self.gui.App.on_close(app)
        app.destroy.assert_called_once_with()
        warn.assert_called_once()


class Document(unittest.TestCase):
    def test_two_rules_for_one_place_are_applied_once(self):
        from yeone_ocr import hanja_rules
        from yeone_ocr.blocks import Block
        from yeone_ocr.normalization import NormalizationOptions, normalize_blocks
        for find, to, text, expected in (("云海", "雲海", "登山見云海甚美", "登山見雲海甚美"), ("雲", "云", "孔子雲學而", "孔子云學而")):
            rules = hanja_rules.validate_hanja_rules(hanja_rules.default_hanja_rules() + [dict(find=find, replace=to, mode="review")])

            def model(batch):
                return {b["id"]: next(c for c in b["candidates"] if c in (to, to[0])) for b in batch}
            out, _report = normalize_blocks([Block(type="para", text=text, page=1)], resolver=model,
                                            options=NormalizationOptions(hanja_rules=rules))
            self.assertEqual(out[0].text, expected)

    def test_control_characters_in_notes_and_the_check_list_do_not_stop_the_book(self):
        from yeone_ocr.blocks import Block
        from yeone_ocr.hwpx_writer import BasicLook, write_hwpx
        from yeone_ocr.presets import resolve_preset
        with tempfile.TemporaryDirectory() as folder:
            for k, (block, inline) in enumerate(((Block(type="uncertain", text="확인", items=["가\x0c나"]), {}),
                                                 (Block(type="para", text="가나다", memos=[(1, "메\x0b모")]), {"memos": False}))):
                out = Path(folder) / f"{k}.hwpx"
                write_hwpx([block], str(out), BasicLook(resolve_preset("basic")), **inline)
                self.assertTrue(out.is_file())


@unittest.skipUnless(__import__("importlib").util.find_spec("tkinter"), "tkinter 없음")
class BookForms(unittest.TestCase):
    def test_saving_an_untouched_list_keeps_a_rule_it_cannot_show(self):
        from yeone_ocr import glyph_rules, gui_quick_review
        with tempfile.TemporaryDirectory() as folder:
            glyph_rules.save(Path(folder), {"挙": "擧"}, set())
            window = SimpleNamespace(work_dir=Path(folder), app=None, close=mock.Mock(), fail=mock.Mock(), KEEP="k", MIXED="m",
                                     saved=glyph_rules.load(Path(folder)),
                                     rows=[{"forms": ["擧", "挙", "舉"], "value": Var("k"), "was": "k", "labels": {"k": None}}])
            with mock.patch.object(gui_quick_review.messagebox, "askyesno", return_value=False):
                gui_quick_review.GlyphFormsWindow.save(window)
            window.fail.assert_not_called()
            self.assertEqual(glyph_rules.load(Path(folder))[0], {"挙": "擧"})


if __name__ == "__main__":
    unittest.main()
