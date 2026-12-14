"""The window/taskbar icon: the shared header artwork and a single, inheritable Tk default."""
import base64
import io
import struct
import sys
import types
from unittest import mock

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
