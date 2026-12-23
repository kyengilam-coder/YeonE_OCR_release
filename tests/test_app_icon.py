"""The window/taskbar icon: the shared header artwork and a single, inheritable Tk default."""
import base64
import io
import struct
import sys
import types
from unittest import mock

import pytest
from PIL import Image, ImageChops

from yeone_ocr import app_icon, gui_art

ICO = app_icon.ASSETS / "YeonE_OCR.ico"


def entries():
    data = ICO.read_bytes()
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1)
    for index in range(count):
        width, height, _, _, planes, bits, size, offset = struct.unpack("<BBBBHHII", data[6 + 16 * index:22 + 16 * index])
        yield width or 256, height or 256, planes, bits, data[offset:offset + size]


def test_every_icon_size_is_a_bmp_entry_that_tk_can_read():
    sizes = []
    for width, height, planes, bits, image in entries():
        assert image[:4] != b"\x89PNG", f"{width}px entry is PNG-compressed; Tk's iconbitmap shows a blank document"
        header, dib_width, dib_height, _, dib_bits = struct.unpack("<IiiHH", image[:16])
        assert (header, dib_width, dib_height, dib_bits, planes, bits) == (40, width, 2 * height, 32, 1, 32)
        sizes.append(width)
    assert sizes == [16, 20, 24, 32, 40, 48, 64, 128, 256]


def test_icon_pixels_match_the_png_assets():
    icon = Image.open(ICO)
    for size in sorted(icon.info["sizes"]):
        icon.size = size
        png = Image.open(app_icon.ASSETS / f"app-icon-{size[0]}.png").convert("RGBA")
        assert icon.convert("RGBA").tobytes() == png.tobytes(), size
        r, g, b, a = png.getpixel((size[0] // 2, size[1] // 2 - 1))
        assert g > b > 140 > r and a == 255, f"{size}: missing mint scan line"


def test_icon_matches_the_command_bar_open_book():
    logo = gui_art.brand_mark(32, "#007865", "#38efcc")
    expected = Image.new("RGBA", (32, 32), "#0D1930")
    expected.alpha_composite(Image.open(io.BytesIO(base64.b64decode(logo))))
    with Image.open(app_icon.ASSETS / "app-icon-40.png") as icon:
        assert icon.getpixel((0, 0))[3] == 0
        diff = ImageChops.difference(icon.crop((4, 4, 36, 36)), expected)
        # The transparent logo is rounded to 8 bits once more before compositing.
        assert all(hi <= 1 for _, hi in diff.getextrema())


def test_windows_registers_only_one_default_icon_for_all_windows(monkeypatch):
    tk = types.ModuleType("tkinter")
    tk.TclError = type("TclError", (Exception,), {})
    tk.PhotoImage = lambda master, file: ("photo", file)
    monkeypatch.setitem(sys.modules, "tkinter", tk)
    monkeypatch.setattr(app_icon.sys, "platform", "win32")
    window = mock.Mock()
    app_icon.apply_window_icon(window)
    window.iconbitmap.assert_not_called()
    args = window.iconphoto.call_args.args
    assert args[0] is True and [file.rsplit("-", 1)[1] for _, file in args[1:]] == \
        [f"{size}.png" for size in app_icon.ICON_SIZES]

    window = mock.Mock()
    window.iconphoto.side_effect = tk.TclError("PNG unavailable")
    app_icon.apply_window_icon(window)
    window.iconbitmap.assert_called_once_with(default=str(ICO))

    window = mock.Mock()
    tk.PhotoImage = mock.Mock(side_effect=OSError("missing PNG"))
    window.iconbitmap.side_effect = tk.TclError("missing ICO")
    app_icon.apply_window_icon(window)
    window.iconphoto.assert_not_called()
    window.iconbitmap.assert_called_once_with(default=str(ICO))


def test_only_our_own_shortcut_icons_are_replaced():
    program = r"C:\Apps\YeonE_OCR-Windows-x64.exe"
    for ours in ("", program, program.upper(), r"C:\Apps\_internal\yeone_ocr\assets\YeonE_OCR.ico",
                 r"C:\Users\me\.yeone_ocr\icons\YeonE_OCR-0123456789ab.ico"):
        assert app_icon._own_icon(ours, program), ours
    for chosen in (r"C:\Icons\star.ico", r"%SystemRoot%\System32\shell32.dll"):
        assert not app_icon._own_icon(chosen, program), chosen


def test_shortcuts_are_left_alone_when_the_app_runs_from_source(monkeypatch):
    monkeypatch.setattr(app_icon, "_ShellLinks", mock.Mock(side_effect=AssertionError("touched a shortcut")))
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert app_icon.refresh_shortcut_icons() == []


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 바로가기")
def test_a_pinned_shortcut_gets_the_current_icon_and_keeps_its_target(tmp_path):
    pins, store = tmp_path / "작업 표시줄", tmp_path / "icons"
    pins.mkdir()
    program, other = tmp_path / "바탕 화면" / "YeonE_OCR-Windows-x64.exe", tmp_path / "YeonE_OCR-old.exe"
    program.parent.mkdir()
    program.write_bytes(b"MZ")
    other.write_bytes(b"MZ")
    mine, theirs = pins / "연어OCR · 한자·한글 문헌 OCR.lnk", pins / "다른 앱.lnk"
    with app_icon._ShellLinks() as shell:
        shell.create(mine, program)
        shell.create(theirs, other)
    before = theirs.read_bytes()
    run = lambda: app_icon.refresh_shortcut_icons(program, [(pins, "*.lnk")], store)
    assert run() == [mine]
    with app_icon._ShellLinks() as shell:
        target, icon, index = shell.read(mine)
    assert target.lower().endswith("yeone_ocr-windows-x64.exe") and index == 0
    assert app_icon.Path(icon).read_bytes() == ICO.read_bytes() and app_icon.Path(icon).name != "YeonE_OCR.ico"
    assert theirs.read_bytes() == before
    assert run() == []                               # nothing left to change on the next start
