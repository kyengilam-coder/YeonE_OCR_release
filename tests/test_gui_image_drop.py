"""Synthetic Explorer drops against our image card only, no clipboard or shell automation."""
import subprocess
import sys
from types import SimpleNamespace

import pytest

from yeone_ocr import gui_image_drop as drop


def test_folder_and_file_order(tmp_path):
    folder = tmp_path / "문헌 十"
    folder.mkdir()
    first = folder / "도판2.PNG"
    last = folder / "도판10.jpg"
    middle = tmp_path / "도판5.TIFF"
    nested = folder / "다른 책"
    nested.mkdir()
    for source in (first, last, middle, nested / "도판1.PNG", folder / "메모.txt"):
        source.touch()
    assert drop._images([str(middle), str(last), str(folder)]) == list(map(str, (first, middle, last)))


@pytest.mark.parametrize("name", ["not-found.png", "empty", "scan.pdf"])
def test_rejects_incomplete_or_unsupported_drop_batches(tmp_path, name):
    good = tmp_path / "p1.png"
    good.touch()
    (tmp_path / "empty").mkdir()
    (tmp_path / "scan.pdf").touch()
    with pytest.raises(ValueError):
        drop._images([str(good), str(tmp_path / name)])


@pytest.mark.parametrize("state", [
    {"_selected_tab": 0}, {"_selected_tab": 1}, {"_selected_tab": 3}, {"_active_input": 0},
    {"_inputs_ready": False}, {"running": True}, {"_bundle_in_progress": True}, {"_closing": True},
    {"_update_installing": True}, {"_planning": True},
])
def test_only_accepts_stable_idle_image_input(state):
    root = SimpleNamespace(_selected_tab=2, _active_input=2, _inputs_ready=True)
    assert drop._idle(root)
    vars(root).update(state)
    assert not drop._idle(root)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows native drag and drop")
def test_windows_drop_lifecycle(tmp_path):
    subprocess.run([sys.executable, "-X", "utf8", "-B", "-c",
                    "from tests.test_gui_image_drop import _check_window; _check_window()",
                    str(tmp_path)], check=True, timeout=90)


def _check_window():
    import ctypes as ct
    import struct
    import tkinter as tk
    from ctypes import wintypes as w
    from pathlib import Path

    from PIL import Image

    from yeone_ocr import windows_prompt as win

    kernel = ct.WinDLL("kernel32")
    alloc = win.function(kernel, "GlobalAlloc", w.HANDLE, w.UINT, ct.c_size_t)
    lock = win.function(kernel, "GlobalLock", ct.c_void_p, w.HANDLE)
    unlock = win.function(kernel, "GlobalUnlock", w.BOOL, w.HANDLE)
    size = win.function(kernel, "GlobalSize", ct.c_size_t, w.HANDLE)
    styles = win.function(win.user, "GetWindowLongW", w.LONG, w.HWND, ct.c_int)
    enable = win.function(win.user, "EnableWindow", w.BOOL, w.HWND, w.BOOL)

    folder = Path(sys.argv[-1]) / "그림 𠀀"
    folder.mkdir()
    source = folder / "약재 圖.png"
    Image.new("RGB", (12, 12), "white").save(source)
    root = tk.Tk()
    root.attributes("-alpha", 0.0)
    root.geometry("180x90")
    root._selected_tab = root._active_input = 2
    root._inputs_ready = True
    root.pdf = lambda: ""
    card = tk.Frame(root)
    card.pack(fill="both", expand=True)
    child = tk.Label(card, text="이미지 OCR")
    child.pack()
    root._book_cards = {2: {"body": card}}
    received, errors = [], []
    root._append_image_input = received.append
    root.report_callback_exception = lambda *args: errors.append(args)

    def pump(ms=400):                 # several of the card's 80 ms looks, on a slow PC too
        root.after(ms, root.quit)
        root.mainloop()
        assert not errors

    def send_file():
        payload = struct.pack("<IiiII", 20, 0, 0, 0, 1) + (str(folder) + "\0\0").encode("utf-16-le")
        handle = alloc(0x42, len(payload))
        assert handle
        buf = lock(handle)
        assert buf
        ct.memmove(buf, payload, len(payload))
        unlock(handle)
        win.send(card.winfo_id(), drop._WM_DROPFILES, handle, 0)
        assert not size(handle), "the application must release HDROP, including ignored drops"

    try:
        assert drop.install_image_drop(root)
        assert drop.install_image_drop(root)
        pump()
        assert styles(card.winfo_id(), -20) & 0x10  # WS_EX_ACCEPTFILES
        root.running = True
        send_file()
        pump()
        assert not received and not styles(card.winfo_id(), -20) & 0x10
        root.running = False
        pump()
        child.grab_set()
        send_file()
        pump()
        assert not received and not styles(card.winfo_id(), -20) & 0x10
        child.grab_release()
        card.pack_forget()
        pump()
        assert not styles(card.winfo_id(), -20) & 0x10
        card.pack(fill="both", expand=True)
        pump()
        native = root._image_drop.ancestor(card.winfo_id(), 2)
        enable(native, False)
        send_file()
        pump()
        assert not received and not styles(card.winfo_id(), -20) & 0x10
        enable(native, True)
        pump()
        send_file()
        root.pdf = lambda: "다른 입력.png"
        pump()
        assert not received
        send_file()
        assert not received
        for _ in range(60):
            pump()
            if received:
                break
        assert received == [[str(source)]]
        pump()
        send_file()
        card.destroy()
        pump()
        assert root._image_drop is None
        assert received == [[str(source)]]
    finally:
        root.destroy()
