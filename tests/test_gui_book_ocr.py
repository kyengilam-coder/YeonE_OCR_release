"""Local OCR choices follow defaults until explicitly changed for a PDF."""

import subprocess
import sys
import tkinter as tk
from tkinter import ttk
from types import SimpleNamespace

import pytest

from yeone_ocr.gui_book_ocr import BookOCRFields, effective


@pytest.mark.parametrize(
    "key,choice,common,override",
    [
        ("local_profile", "mixed", "traditional", "mixed"),
        ("local_profile", "simplified", "mixed", "simplified"),
        ("local_columns", "off", True, False),
        ("local_line_verification", "on", False, True),
    ],
)
def test_override_only_for_pdf(key, choice, common, override):
    app = SimpleNamespace(pdf=lambda: "sample.PDF", _active_input=0)
    assert effective(app, key, common) == common
    for invalid in ("default", "invalid", True):
        app._book_overrides = {key: invalid}
        assert effective(app, key, common) == common
    app._book_overrides = {key: choice}
    assert effective(app, key, common) == override
    app._active_input = 2
    assert effective(app, key, common) == common
    app._active_input = 0
    app.pdf = lambda: "sample.png"
    assert effective(app, key, common) == common


def test_book_fields():
    # Keep Tk's default interpreter and variable traces local to this test.
    run = subprocess.run(
        [sys.executable, "-B", "-c", "from tests.test_gui_book_ocr import exercise; exercise()"],
        timeout=30,
        check=False,
    )
    if run.returncode == 77:
        pytest.skip("Tk needs a graphical display")
    run.check_returncode()


def exercise():
    from yeone_ocr.gui import LOCAL_PROFILE_LABELS

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        if "display" in str(exc):
            sys.exit(77)
        raise
    root.withdraw()
    try:
        parent = ttk.Frame(root)
        parent.pack()
        profile = tk.StringVar(root, LOCAL_PROFILE_LABELS["mixed"])
        columns = tk.BooleanVar(root, False)
        app = SimpleNamespace(
            v_local_profile=profile,
            v_local_columns=columns,
            cfg={"local_line_verification": True},
            _book_overrides={"local_columns": "on", "local_profile": "default"},
        )
        fields = BookOCRFields(parent, app)
        boxes = fields.controls
        assert fields.values() == {
            "local_profile": "default",
            "local_columns": "on",
            "local_line_verification": "default",
        }
        assert "한글·한자 혼용" in boxes["local_profile"].get()
        assert "켬" in boxes["local_line_verification"].get()
        profile.set(LOCAL_PROFILE_LABELS["simplified"])
        assert "간체·중문" in boxes["local_profile"].get()
        boxes["local_profile"].current(1)
        profile.set(LOCAL_PROFILE_LABELS["mixed"])
        assert fields.values()["local_profile"] == "traditional"
        boxes["local_columns"].current(0)
        assert "끔" in boxes["local_columns"].get()
        columns.set(True)
        assert "켬" in boxes["local_columns"].get()
        assert fields.values()["local_columns"] == "default"
        assert app._book_overrides["local_columns"] == "on"
        fields.set_busy(True)
        assert all(box.instate(["disabled"]) for box in boxes.values())
        fields.set_busy(False)
        assert all(box.instate(["readonly", "!disabled"]) for box in boxes.values())
        parent.destroy()
        assert not profile.trace_info() and not columns.trace_info()
    finally:
        root.destroy()
