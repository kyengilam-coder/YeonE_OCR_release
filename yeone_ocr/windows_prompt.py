"""Use the Windows Unicode edit control for Korean IME composition."""
from collections import deque
import ctypes as ct
from ctypes import wintypes as w
import tkinter as tk
from tkinter import font

user = ct.WinDLL("user32", use_last_error=True)
controls = ct.WinDLL("comctl32")
try:
    # Load the Windows component, never a copy from an input document's folder.
    _rich_edit = ct.WinDLL("Msftedit.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
except OSError:
    _rich_edit = None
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
unsubclass = function(controls, "RemoveWindowSubclass", w.BOOL, w.HWND, callback_type, ct.c_size_t)
destroy = function(user, "DestroyWindow", w.BOOL, w.HWND)
default_proc = function(controls, "DefSubclassProc", ct.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
new_font = function(gdi, "CreateFontW", w.HANDLE, *([ct.c_int] * 5 + [w.DWORD] * 8 + [w.LPCWSTR]))
free_font = function(gdi, "DeleteObject", w.BOOL, w.HANDLE)


def _create_editor(parent):
    # The legacy EDIT sends several nested notifications through Python per
    # composed character. RichEdit can commit IME text and repaint in batches.
    # WS_CHILD | WS_VISIBLE | WS_VSCROLL | ES_MULTILINE | ES_AUTOVSCROLL | ES_WANTRETURN
    args = ("", 0x50201044, 0, 0, 1, 1, parent, None, None, None)
    if _rich_edit is not None:
        hwnd = create(0x200, "RICHEDIT50W", *args)
        if hwnd:
            # EM_SETTEXTMODE must be sent before adding content. In plaintext
            # mode pasting a document never embeds its formatting or objects.
            if send(hwnd, 0x459, 0x01 | 0x08 | 0x20, 0) == 0:
                return hwnd, True
            destroy(hwnd)
    return create(0x200, "EDIT", *args), False


class WindowsPrompt(tk.Frame):
    """Native multiline text input. Only shortcuts are delivered to Tk."""

    def __init__(self, parent, submit):
        line = font.nametofont("TkDefaultFont").metrics("linespace")
        super().__init__(parent, height=4 * line + 10, takefocus=True)
        self.submit = submit
        self._actions = deque()
        self.handle, self._rich = _create_editor(self.winfo_id())
        if not self.handle:
            raise ct.WinError(ct.get_last_error())
        self._callback = callback_type(self._message)
        if not subclass(self.handle, self._callback, 1, 0):
            destroy(self.handle)
            raise OSError("Windows 입력창을 초기화할 수 없습니다.")
        self._font = new_font(-round(self.winfo_fpixels("10p")), 0, 0, 0, 400,
                              0, 0, 0, 1, 0, 0, 5, 0, "Malgun Gothic")
        send(self.handle, 0x30, self._font or 0, 1)  # WM_SETFONT
        send(self.handle, 0xC5, 0, 0)  # EM_SETLIMITTEXT
        self._size = None
        self.bind("<Configure>", self._resize)
        self.bind("<FocusIn>", lambda e: focus(self.handle))
        self.bind("<Destroy>", self._release)
        self._timer = self.after(12, self._dispatch)

    def _resize(self, event):
        size = event.width, event.height
        if self._size != size:
            self._size = size
            move(self.handle, 0, 0, *size, True)

    def _dispatch(self):
        # Only Tk's event loop may call Tcl. Even after_idle() inside the
        # native subclass can clear _tkinter's saved Python thread state.
        self._timer = self.after(12, self._dispatch)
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
        # The fallback EDIT otherwise re-posts WM_IME_CHAR as WM_CHAR behind
        # later keystrokes, so a fast submit could precede the committed text.
        if msg == 0x286 and not self._rich:
            return default_proc(hwnd, 0x102, key, flags)
        # WM_CHAR is delivered after Windows has processed composition.
        if msg == 0x102:
            if key in (10, 13) and key_state(0x11) < 0:
                if not flags & (1 << 30) and "submit" not in self._actions:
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
        # Detach the ctypes callback before its Python owner goes away.
        if unsubclass(self.handle, self._callback, 1):
            send(self.handle, 0x30, 0, 0)
        if self._font:
            free_font(self._font)
            self._font = None

    def get(self, start, end):
        value = ct.create_unicode_buffer(get_length(self.handle) + 1)
        get_text(self.handle, value, len(value))
        return value.value.replace("\r\n", "\n").replace("\r", "\n")

    def delete(self, start, end):
        set_text(self.handle, "")

    def insert(self, start, text):
        # Preserve a new draft typed while the previous request was running.
        # EM_REPLACESEL inserts directly without reading the entire control.
        value = text.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\r\n")
        position = get_length(self.handle) if start == "end" else 0
        send(self.handle, 0xB1, position, position)
        buffer = ct.create_unicode_buffer(value)
        send(self.handle, 0xC2, 1, ct.addressof(buffer))
