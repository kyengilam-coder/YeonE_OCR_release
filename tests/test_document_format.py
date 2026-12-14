"""Book formatting, inheritance and real application commands, all offline."""
import json
from pathlib import Path
import subprocess
import sys
import tkinter as tk
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pymupdf
import pytest

from yeone_ocr import cli, document_format as fmt, gui
from yeone_ocr.gui_hwpx_layout import Publication
from yeone_ocr.state import BOOK_SETTINGS, clean_book_values, load_book_settings, save_book_settings


@pytest.mark.parametrize("bad", [
    None, 0, [], {"paper": "X"}, {"align": "AUTO"}, {"review": 1}, {"line": 155.2},
    {"hangul": "font\nline"}, {"hanja": "쓰지 못함\ufffe"}, {"title_pt": float("nan")},
    {"margin_top": float("inf")}, {"chapter_line": 221}, {"indent": .3},
    {"body": 10.1}, {"tracking": True}, {"caption_bold": 1}, {"api_key": "test"},
])
def test_validation(bad):
    with pytest.raises(ValueError):
        fmt.clean(bad)
    assert not fmt.clean(bad, strict=False)


def test_imported_values_and_presets_are_allowlisted():
    for value in fmt.PRESETS.values():
        assert fmt.clean(value) == value
    mixed = dict(hanja="  書體  ", latin="", other="Latin", before=0, title_bold=False, command="bad", user=[])
    valid = dict(hanja="書體", other="Latin", before=0, title_bold=False)
    assert fmt.clean(mixed, strict=False) == valid
    assert clean_book_values({fmt.KEY: mixed}) == {fmt.KEY: valid}
    assert fmt.custom_presets({fmt.PRESET_KEY: {"사용자 지정": mixed, "한의학 고전": {}, "x": []}}) == {
        "사용자 지정": valid}


def test_old_book_reset_and_two_windows(tmp_path):
    path = tmp_path / BOOK_SETTINGS
    legacy = dict(hwpx_body_pt=12.5, hwpx_line_percent=174, hwpx_publication_review_colors=True)
    path.write_text(json.dumps({**legacy, "other": "keep"}), encoding="utf8")
    loaded = load_book_settings(tmp_path)
    original = fmt.book(loaded)
    assert original == dict(body=12.5, line=174, review=True)
    save_book_settings(tmp_path, fmt.book_settings(original | {"hanja": "A"}), loaded)
    save_book_settings(tmp_path, fmt.book_settings(original | {"tracking": -1}), loaded)
    got = load_book_settings(tmp_path)
    assert fmt.book(got) == original | {"hanja": "A", "tracking": -1}
    save_book_settings(tmp_path, fmt.book_settings({}), got)
    save_book_settings(tmp_path, fmt.book_settings(fmt.book(got)), got)
    raw = json.loads(path.read_text(encoding="utf8"))
    assert raw["other"] == "keep" and raw[fmt.KEY] == {}
    assert not raw.keys() & legacy.keys()
    assert fmt.book(load_book_settings(tmp_path)) == {}


def test_parser_for_both_workflows():
    common = fmt.PRESETS["한의학 고전"]
    cfg = fmt.common_settings(common)
    app = SimpleNamespace(cfg=cfg, _book_format={"review": True, "hanja": "이 책 書體", "line": 163})
    for cmd in ("run", "build"):
        opts = [cmd, "책.pdf", "--layout", "flow"]
        pub = Publication.read(app)
        pub.apply(opts)
        pub.apply(opts)
        assert opts.count("--hwpx-document-format") == 1
        parsed = cli.build_parser().parse_args(opts)
        assert (parsed.hwpx_body_pt, parsed.hwpx_line_percent) == (12, 163)
        assert not parsed.no_highlight
        assert parsed.hwpx_document_format == pub.extra
        assert pub.extra["hanja"] == "이 책 書體"
    fresh = Publication.read(app, fmt.book_settings({}))
    assert fresh.extra["hanja"] == common["hanja"] and fresh.line == 170
    assert app.cfg == cfg
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["build", "책.pdf", "--hwpx-document-format", '{"ratio":0}'])


def test_explicit_format_must_not_be_silently_ignored():
    parser = cli.build_parser()
    cmd = ["build", "책.pdf", "--hwpx-publication", "--hwpx-document-format", '{"review":false,"line":170}']
    for conflict in ([], ["--layout", "source"], ["--layout", "flow", "--hwpx-original-text"]):
        assert "--layout flow" in cli._check_document(parser.parse_args(cmd + conflict))
    good = parser.parse_args(cmd + ["--layout", "flow"])
    assert not cli._check_document(good)
    assert good.no_highlight and good.hwpx_line_percent == 170


def test_two_books_share_only_defaults(tmp_path):
    run = subprocess.run([sys.executable, "-c",
        "from tests.test_document_format import exercise, Path, sys; exercise(Path(sys.argv[1]))", str(tmp_path)],
        timeout=60)
    if run.returncode == 77:
        pytest.skip("Tk needs a display")
    run.check_returncode()


def exercise(folder, capture=None):
    gui.CONFIG_PATH = folder / "config.json"
    gui.App.check_updates = lambda *args, **kwargs: None
    gui.App._fetch_fx = lambda self: None
    gui.missing_packages = list
    gui.messagebox.showerror = Mock()
    errors = []
    gui.App.report_callback_exception = lambda self, *args: errors.append(args)
    style = gui.App._style

    def hidden(app):
        if sys.platform == "win32":
            app.attributes("-alpha", 0)
        style(app)

    gui.App._style = hidden
    try:
        app = gui.App()
    except tk.TclError as exc:
        if "display" in str(exc):
            sys.exit(77)
        raise

    def open_editor(button):
        button.invoke()
        win = app.grab_current()
        if sys.platform == "win32":
            win.attributes("-alpha", 0)
        app.update()
        return win

    def select(win, name):
        win.choice.set(name)
        win.choice.event_generate("<<ComboboxSelected>>")
        app.update()

    try:
        first, second = (str(folder / name) for name in ("한의학.pdf", "연구 논문.pdf"))
        for name in (first, second):
            with pymupdf.open() as pdf:
                pdf.new_page()
                pdf.save(name)
        app.select_tab(0)
        app.update()
        common = open_editor(app.b_common_format)
        select(common, "한의학 고전")
        if capture:
            capture(common, "common")
        with patch("tkinter.simpledialog.askstring", return_value="내 원서"):
            common.save_preset()
        common.save_button.invoke()
        assert fmt.common(gui.load_config())["hanja"] == "Source Han Serif TC Medium"
        app._use_pdf(first)
        app.update()
        app.make_book_rule()
        owner = app._rule_generation_dialog
        app.update()
        edit = open_editor(owner.form.format_button)
        assert not edit.fields.get_values()
        edit.fields._fields["hanja"][0].set("이 책 글꼴")
        edit.fields._fields["chapter_pt"][0].set("19")
        if capture:
            capture(edit, "book")
        edit.save_button.invoke()
        assert not vars(app).get("_book_format")
        assert Publication.read(app).extra["chapter_pt"] == 18
        options = owner._preview_options()
        assert json.loads(options[options.index("--hwpx-document-format") + 1])["chapter_pt"] == 19
        common = open_editor(app.b_common_format)
        common.fields._fields["line"][0].set("175")
        common.save_button.invoke()
        assert owner.form.typography.get().line == 175
        assert owner.save_selection()
        owner.close()
        assert fmt.book(load_book_settings(app.work())) == {"chapter_pt": 19, "hanja": "이 책 글꼴"}
        app._use_pdf(second)
        app.update()
        assert Publication.read(app).extra["chapter_pt"] == 18
        edit = open_editor(app.b_layout_format)
        select(edit, "내 원서")
        assert edit.fields.get_values()["line"] == 170
        edit.close()
        app._use_pdf(first)
        app.update()
        assert Publication.read(app).line == 175 and Publication.read(app).extra["chapter_pt"] == 19
        edit = open_editor(app.b_layout_format)
        edit.reset()
        with patch.object(app, "_save_book", return_value=False):
            edit.save()
        gui.messagebox.showerror.assert_called_once()
        assert edit.winfo_exists() and Publication.read(app).extra["chapter_pt"] == 19
        edit.save_button.invoke()
        assert not fmt.book(load_book_settings(app.work()))
        assert Publication.read(app).extra["chapter_pt"] == 18
        assert not errors, errors
    finally:
        app.destroy()
