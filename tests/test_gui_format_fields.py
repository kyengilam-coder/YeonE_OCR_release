"""Document formatting must not freeze inherited values when a book is saved."""
import sys
import tkinter as tk
from unittest.mock import Mock

import pytest

from yeone_ocr.document_format import DEFAULTS, GROUPS, PRESETS
from yeone_ocr.gui_format_fields import FormatFields


@pytest.fixture(scope="module")
def window():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"Tk needs a display ({exc})")
    if sys.platform == "win32":
        root.attributes("-alpha", 0)
    errors = []
    root.report_callback_exception = lambda *exc: errors.append(exc)
    yield root
    root.destroy()
    assert not errors


@pytest.fixture
def editor(window):
    window.geometry("780x380")
    form = FormatFields(window, px=int, changed=Mock())
    form.pack(fill="both", expand=True)
    window.update()
    yield form
    form.destroy()


def test_sparse_values_and_reset(editor):
    base = DEFAULTS | dict(body=12, indent=2, review=True, heading_hangul="Example")
    overrides = dict(indent=0, review=False, item_bold=False, quote_pt=10, heading_hanja="書體 Medium")
    editor.set_values(overrides, base)
    assert editor.get_values() == overrides
    assert editor._fields["body"][0].get() == "12"
    assert editor._fields["heading_hangul"][0].get() == "Example"
    editor.changed.assert_not_called()
    editor._fields["line"][0].set("172")
    assert editor.get_values() == overrides | {"line": 172}
    editor.changed.assert_called_once_with()
    editor._fields["body"][0].set("12.0")
    assert "body" not in editor.get_values()
    editor._fields["indent"][2].invoke()
    assert editor._fields["indent"][0].get() == "2"
    assert "indent" not in editor.get_values()
    editor.reset()
    assert editor.get_values() == {}
    for values in PRESETS.values():
        editor.set_values(values, DEFAULTS)
        assert editor.get_values() == values


def test_role_overrides_and_preview(editor, window):
    editor.set_values({"chapter_bold": False, "note_pt": 10}, {"chapter_pt": 22})
    editor.tabs.select(editor.roles)
    for group in GROUPS:
        editor.group.current(list(GROUPS).index(group))
        editor.group.event_generate("<<ComboboxSelected>>")
        window.update()
        assert GROUPS[group] in editor._preview.title["text"]
        if group == "chapter":
            assert "22 pt" in editor._preview.detail["text"]
            editor._fields["chapter_pt"][0].set("18.5")
            editor._fields["chapter_align"][0].set("가운데")
            assert editor.get_values()["chapter_align"] == "CENTER"
            editor._restore_group.invoke()
            assert editor.get_values() == {"note_pt": 10}
    assert editor.get_values() == {"note_pt": 10}


def test_hidden_invalid_value_and_missing_font(editor, window):
    editor._fields["body"][0].set("12.333")
    editor.tabs.select(editor.fonts)
    window.update()
    with pytest.raises(ValueError, match="글자 크기.*9~15"):
        editor.get_values()
    editor._fields["body"][2].invoke()
    name = "My uninstalled font 947"
    editor._fields["hanja"][0].set(name)
    window.update()
    assert "설치되지 않은 글꼴" in editor._preview.message["text"]
    assert editor.get_values() == {"hanja": name}
    assert editor._fields["hanja"][4]["values"]


def test_missing_font_does_not_oscillate_between_column_widths(editor, window):
    window.geometry("888x469")
    editor.set_values({"hanja": "uninstalled face 947"}, DEFAULTS)
    widths = []
    editor._preview.bind("<Configure>", lambda e: widths.append(e.width), add="+")
    window.update()
    assert len(widths) < 10
    assert "설치되지 않은 글꼴" in editor._preview.message["text"]


def test_review_colour_and_scroll_do_not_modify_other_fields(editor, window):
    window.geometry("540x240")
    editor._fields["review"][4].set("표시하기")
    window.update()
    assert editor._preview.text.tag_ranges("검수")
    combo = editor._fields["line"][4]
    combo.event_generate("<MouseWheel>", delta=-120)
    window.update()
    assert editor.body.canvas.yview()[0] > 0
    assert editor.get_values() == {"review": True}


def test_small_window_and_paper_preview(editor, window):
    editor.tabs.select(editor.paper)
    editor._fields["paper"][0].set("B5")
    window.geometry("480x240")
    window.update()
    assert len(editor.tabs.tabs()) == 5
    editor.tabs.select(editor._preview_tab)
    window.update()
    assert editor._preview.diagram.winfo_ismapped()
    assert "176 × 250" in editor._preview.detail["text"]
    window.geometry("780x380")
    window.update()
    assert len(editor.tabs.tabs()) == 4
    assert editor._preview.diagram.winfo_ismapped()
    assert editor.get_values() == {"paper": "B5"}
