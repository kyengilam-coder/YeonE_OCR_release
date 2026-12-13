"""Use the Windows Unicode edit control for Korean IME composition."""
from collections import deque
import ctypes as ct
from ctypes import wintypes as w
import tkinter as tk
from tkinter import font

user = ct.WinDLL("user32", use_last_error=True)
controls = ct.WinDLL("comctl32")
gdi = ct.WinDLL("gdi32")
callback_type = ct.WINFUNCTYPE(ct.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM,
                              ct.c_size_t, ct.c_size_t)


def function(dll, name, result, *args):
    proc = getattr(dll, name)
    proc.restype = result
    proc.argtypes = args
    return proc


create = function(user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD,
                  ct.c_int, ct.c_int, ct.c_int, ct.c_int, w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
move = function(user, "MoveWindow", w.BOOL, w.HWND, ct.c_int, ct.c_int, ct.c_int, ct.c_int, w.BOOL)
send = function(user, "SendMessageW", ct.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
get_length = function(user, "GetWindowTextLengthW", ct.c_int, w.HWND)
get_text = function(user, "GetWindowTextW", ct.c_int, w.HWND, w.LPWSTR, ct.c_int)
set_text = function(user, "SetWindowTextW", w.BOOL, w.HWND, w.LPCWSTR)
focus = function(user, "SetFocus", w.HWND, w.HWND)
key_state = function(user, "GetKeyState", ct.c_short, ct.c_int)
subclass = function(controls, "SetWindowSubclass", w.BOOL, w.HWND, callback_type, ct.c_size_t, ct.c_size_t)
default_proc = function(controls, "DefSubclassProc", ct.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
new_font = function(gdi, "CreateFontW", w.HANDLE, *([ct.c_int] * 5 + [w.DWORD] * 8 + [w.LPCWSTR]))
free_font = function(gdi, "DeleteObject", w.BOOL, w.HANDLE)


class WindowsPrompt(tk.Frame):
    """A multiline native EDIT owns keystrokes and commits the IME result once."""

    def __init__(self, parent, submit):
        line = font.nametofont("TkDefaultFont").metrics("linespace")
        super().__init__(parent, height=4 * line + 10, takefocus=True)
        self.submit = submit
        self._actions = deque()
        # WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN
        self.handle = create(0x200, "EDIT", "", 0x50201044, 0, 0, 1, 1, self.winfo_id(), None, None, None)
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        self._callback = callback_type(self._message)
        if not subclass(self.handle, self._callback, 1, 0):
            raise OSError("Windows 입력창을 초기화할 수 없습니다.")
        self._font = new_font(-round(self.winfo_fpixels("10p")), 0, 0, 0, 400,
                              0, 0, 0, 1, 0, 0, 5, 0, "Malgun Gothic")
        send(self.handle, 0x30, self._font or 0, 1)  # WM_SETFONT
        send(self.handle, 0xC5, 0, 0)  # EM_SETLIMITTEXT
        self.bind("<Configure>", lambda e: move(self.handle, 0, 0, e.width, e.height, True))
        self.bind("<FocusIn>", lambda e: focus(self.handle))
        self.bind("<Destroy>", self._release)
        self._timer = self.after(25, self._dispatch)

    def _dispatch(self):
        # Only Tk's event loop may call Tcl. Even after_idle() inside the
        # native subclass can clear _tkinter's saved Python thread state.
        self._timer = self.after(25, self._dispatch)
        if not self._actions:
            return
        action = self._actions.popleft()
        if action == "submit":
            self.submit()
        else:
            target = self.tk_focusPrev() if action == "prev" else self.tk_focusNext()
            if target:
                target.focus_set()

    def _message(self, hwnd, msg, key, flags, subclass_id, data):
        # WM_CHAR is delivered after Windows has processed composition.
        if msg == 0x102:
            if key in (10, 13) and key_state(0x11) < 0:
                self._actions.append("submit")
                return 0
            if key == 1:  # Ctrl+A
                send(hwnd, 0xB1, 0, -1)
                return 0
            if key == 9:
                self._actions.append("prev" if key_state(0x10) < 0 else "next")
                return 0
        return default_proc(hwnd, msg, key, flags)

    def _release(self, event):
        self.after_cancel(self._timer)
        self._actions.clear()
        if self._font:
            free_font(self._font)
            self._font = None

    def get(self, start, end):
        value = ct.create_unicode_buffer(get_length(self.handle) + 1)
        get_text(self.handle, value, len(value))
        return value.value.replace("\r\n", "\n")

    def delete(self, start, end):
        set_text(self.handle, "")

    def insert(self, start, text):
        value = text + self.get("1.0", "end-1c")
        set_text(self.handle, value.replace("\n", "\r\n"))
