"""Exercise native prompt input in its own Tcl process, with no clipboard or AI access."""
import subprocess
import sys

import pytest


@pytest.mark.skipif(sys.platform != "win32", reason="Native Windows edit controls")
def test_native_prompt_burst_multiline_and_shortcuts():
    subprocess.run([sys.executable, "-c",
                    "from tests.test_windows_prompt_latency import exercise_prompt; exercise_prompt()"],
                   check=True, timeout=30)


def exercise_prompt():
    import tkinter as tk
    from yeone_ocr import windows_prompt as win

    post = win.function(win.user, "PostMessageW", win.w.BOOL, win.w.HWND,
                        win.w.UINT, win.w.WPARAM, win.w.LPARAM)
    root = tk.Tk()
    root.withdraw()
    try:
        for fallback in (False, True):
            if fallback:
                win._rich_edit = None
            results = []
            control = win.WindowsPrompt(root, lambda: results.append(control.get("1.0", "end-1c")))
            if not fallback:
                # EM_GETTEXTMODE / TM_PLAINTEXT
                assert win.send(control.handle, 0x45A, 0, 0) & 1
            sentence = "약재명과 설명을 구분하고 한자 人蔘을 유지해 줘. 𠀀"
            control.insert("1.0", (sentence + "\r\n") * 150)
            control.insert("1.0", "맨 앞\n")
            control.insert("end", "끝")
            assert control.get("1.0", "end-1c") == "맨 앞\n" + (sentence + "\n") * 150 + "끝"

            # Ctrl+A and a burst of committed Korean/CJK input, queued through
            # the Windows message pump rather than a Tcl event callback.
            win.key_state = lambda key: -1 if key == 0x11 else 0
            assert post(control.handle, 0x102, 1, 0)
            text = "가우본초의 문단과 글꼴을 정리해 줘. 人蔘 " * 12
            for c in text:
                assert post(control.handle, 0x286 if ord(c) > 127 else 0x102, ord(c), 0)
            assert post(control.handle, 0x102, 10, 0)
            assert post(control.handle, 0x102, 10, 1 << 30)  # held shortcut
            root.after(600, root.quit)
            root.mainloop()
            assert results == [text]

            # A queued shortcut cannot submit after the editor closes.
            win.send(control.handle, 0x102, 10, 0)
            control.destroy()
            root.after(40, root.quit)
            root.mainloop()
            assert results == [text]
    finally:
        root.destroy()
