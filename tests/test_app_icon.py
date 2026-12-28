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


def test_only_the_portable_file_takes_no_explicit_id(monkeypatch, tmp_path):
    import ctypes
    shell = mock.Mock()
    monkeypatch.setattr(ctypes, "windll", shell, raising=False)
    monkeypatch.setattr(app_icon.sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "apps" / "YeonE_OCR.exe"))
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "temp" / "_MEI1"), raising=False)
    app_icon.set_windows_app_id()
    shell.shell32.SetCurrentProcessExplicitAppUserModelID.assert_not_called()
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "apps" / "_internal"))      # installed
    app_icon.set_windows_app_id()
    shell.shell32.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with(app_icon.APP_ID)
    shell.reset_mock()
    monkeypatch.delattr(sys, "frozen")
    app_icon.set_windows_app_id()
    shell.shell32.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with(app_icon.APP_ID)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 창 아이콘")
def test_the_taskbar_icon_is_the_artwork_and_not_blank():
    import ctypes
    import tkinter as tk
    from ctypes import wintypes
    user32, gdi32 = ctypes.WinDLL("user32"), ctypes.WinDLL("gdi32")
    user32.SendMessageW.restype = ctypes.c_ssize_t
    user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
    user32.GetDC.restype = gdi32.CreateCompatibleDC.restype = gdi32.CreateCompatibleBitmap.restype = gdi32.SelectObject.restype = ctypes.c_void_p
    user32.GetDC.argtypes = (ctypes.c_void_p,)
    gdi32.CreateCompatibleDC.argtypes = (ctypes.c_void_p,)
    gdi32.CreateCompatibleBitmap.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
    gdi32.SelectObject.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
    gdi32.GetPixel.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int)
    user32.DrawIconEx.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint)
    window = tk.Tk()
    try:
        app_icon.apply_window_icon(window)
        window.update()
        assert len(window._app_icon_handles) == 2
        icon = user32.SendMessageW(int(window.wm_frame(), 16), 0x007F, 1, 0)       # WM_GETICON, ICON_BIG
        assert icon
        screen = user32.GetDC(None)
        canvas = gdi32.CreateCompatibleDC(screen)
        gdi32.SelectObject(canvas, gdi32.CreateCompatibleBitmap(screen, 48, 48))
        assert user32.DrawIconEx(canvas, 0, 0, icon, 48, 48, 0, None, 3)
        colors = {gdi32.GetPixel(canvas, x, y) for x in range(0, 48, 3) for y in range(0, 48, 3)}
        green = [c for c in colors if (c >> 8 & 255) > 120 and (c & 255) < 110]
        assert len(colors) > 5 and green                                          # the turquoise frame of the artwork
    finally:
        window.destroy()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 바로가기")
def test_a_shortcut_to_another_copy_is_mended_only_when_its_icon_file_is_gone(tmp_path):
    links, store = tmp_path / "links", tmp_path / "icons"
    links.mkdir()
    program, old = tmp_path / "YeonE_OCR-Windows-x64.exe", tmp_path / "old" / "YeonE_OCR.exe"
    old.parent.mkdir()
    for file in (program, old):
        file.write_bytes(b"MZ")
    icons = tmp_path / "old" / "YeonE_OCR.ico"
    icons.write_bytes(ICO.read_bytes())
    link = links / "연어OCR.lnk"
    with app_icon._ShellLinks() as shell:
        shell.create(link, old)
        assert shell.set_icon(link, old, icons)
    run = lambda: app_icon.refresh_shortcut_icons(program, [(links, "*.lnk")], store)
    assert run() == []
    icons.unlink()
    assert run() == [link]
    with app_icon._ShellLinks() as shell:
        target, icon, _ = shell.read(link)
    assert target.lower().endswith("yeone_ocr.exe") and app_icon.Path(icon).is_file()
