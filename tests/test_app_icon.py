"""The window/taskbar icon: an ICO Tk can read, and PNG icons applied after it on Windows."""
import struct
import sys
import types
from unittest import mock

from PIL import Image

from yeone_ocr import app_icon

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


def test_windows_sets_the_ico_and_then_the_png_icons(monkeypatch):
    tk = types.ModuleType("tkinter")
    tk.TclError = type("TclError", (Exception,), {})
    tk.PhotoImage = lambda master, file: ("photo", file)
    monkeypatch.setitem(sys.modules, "tkinter", tk)
    monkeypatch.setattr(app_icon.sys, "platform", "win32")
    window = mock.Mock()
    app_icon.apply_window_icon(window)
    window.iconbitmap.assert_called_once_with(default=str(ICO))
    args = window.iconphoto.call_args.args
    assert args[0] is True and [file.rsplit("-", 1)[1] for _, file in args[1:]] == \
        ["16.png", "32.png", "48.png", "64.png", "128.png", "256.png"]
    window.iconbitmap.side_effect = tk.TclError("cannot read")      # an unreadable ICO still gets the PNG icons
    window.iconphoto.reset_mock()
    app_icon.apply_window_icon(window)
    window.iconphoto.assert_called_once()
