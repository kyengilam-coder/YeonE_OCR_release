"""Receive Explorer file drops on the image card, without an external Tk extension."""
from __future__ import annotations

import ctypes as ct
import sys
from ctypes import wintypes as w
from pathlib import Path
from queue import SimpleQueue
from threading import Thread
from tkinter import TclError, messagebox

_WM_DROPFILES = 0x0233
_WM_NCDESTROY = 0x0082


def _idle(app):
    # Called from a native window procedure too. Never enter Tcl here.
    state = vars(app)
    return (state.get("_selected_tab") == 2 and state.get("_active_input") == 2
            and state.get("_inputs_ready") and not any(state.get(key) for key in (
                "running", "_planning", "_closing", "_update_installing", "_bundle_in_progress")))


def _images(names):
    # Keep the same file formats, non-recursive folder handling and page order as OCR.
    from .pdfio import _natural_key, image_sources

    sources = {}
    for name in names:
        path = Path(name)
        batch = image_sources(path)
        if not batch or (len(batch) == 1 and batch[0] == path and not path.is_file()):
            raise ValueError(f"이미지 파일이나 이미지가 있는 폴더를 넣어 주세요.\n{path.name}")
        sources.update(dict.fromkeys(batch))
    return [str(path) for path in sorted(sources, key=_natural_key)]


def _scan(names, results):
    # The worker only sees data. If a network folder stalls, the UI stays usable.
    try:
        results.put((_images(names), ""))
    except Exception as exc:  # noqa: BLE001 - the GUI must always get a completion on this queue
        results.put(([], str(exc)))


def _files(query, handle):
    names = []
    for index in range(query(handle, 0xFFFFFFFF, None, 0)):
        size = query(handle, index, None, 0)
        buf = ct.create_unicode_buffer(size + 1)
        if not size or query(handle, index, buf, len(buf)) != size:
            raise OSError("가져온 파일의 경로를 읽을 수 없습니다.")
        names.append(buf.value)
    return names


class _DropTarget:
    def __init__(self, app, widget, on_paths):
        from . import windows_prompt as win

        self.win = win
        shell = ct.WinDLL("shell32.dll", winmode=0x800)  # LOAD_LIBRARY_SEARCH_SYSTEM32
        self.accept = win.function(shell, "DragAcceptFiles", None, w.HWND, w.BOOL)
        self.query = win.function(shell, "DragQueryFileW", w.UINT, w.HANDLE, w.UINT, w.LPWSTR, w.UINT)
        self.finish = win.function(shell, "DragFinish", None, w.HANDLE)
        self.ancestor = win.function(win.user, "GetAncestor", w.HWND, w.HWND, w.UINT)
        self.enabled = win.function(win.user, "IsWindowEnabled", w.BOOL, w.HWND)
        self.visible = win.function(win.user, "IsWindowVisible", w.BOOL, w.HWND)
        self.app, self.widget, self.on_paths = app, widget, on_paths
        self.handle = widget.winfo_id()
        self.pending = self.results = self.timer = self.source = None
        self.active = False
        self.callback = win.callback_type(self._message)
        if not self.handle or not win.subclass(self.handle, self.callback, id(self), 0):
            raise OSError("이미지 놓기를 사용할 수 없습니다.")

    def _detach(self):
        if self.handle:
            self.accept(self.handle, False)
            self.win.unsubclass(self.handle, self.callback, id(self))
            self.handle = None

    def close(self, event=None):
        self._detach()
        if self.timer is not None:
            self.widget.after_cancel(self.timer)
            self.timer = None
        self.pending = self.results = None
        self.app._image_drop = None

    def _available(self):
        # The Tk wrapper can change when first mapped. A native modal disables that root.
        return _idle(self.app) and self.visible(self.handle) and self.enabled(self.ancestor(self.handle, 2))

    def _message(self, hwnd, msg, key, flags, subclass_id, data):
        if msg == _WM_DROPFILES:
            # As in WindowsPrompt, not even after_idle is safe from a Tk subclass.
            # Copy the UTF-16 paths, release the shell handle and return immediately.
            try:
                if self.active and self.pending is None and self._available():
                    self.pending = _files(self.query, key)
            except Exception:  # noqa: BLE001 - exceptions must not escape the native callback
                self.pending = []
            finally:
                self.finish(key)
            return 0
        if msg == _WM_NCDESTROY:
            self._detach()
        return self.win.default_proc(hwnd, msg, key, flags)

    def poll(self):
        if not self.handle:
            return
        self.timer = self.widget.after(80, self.poll)
        # Tcl-created menus and combobox popdowns have no Python widget for grab_current().
        ready = self._available() and not self.widget.tk.call("grab", "current", self.widget._w)
        source = self.app.pdf() if ready else None
        if not ready or self.source != source:
            # Don't append to a new book selected while a slow folder was being scanned.
            self.pending = self.results = None
        self.source = source
        if self.pending is not None:
            names, self.pending = self.pending, None
            self.results = SimpleQueue()
            Thread(target=_scan, args=(names, self.results), daemon=True).start()
        active = bool(ready and self.results is None)
        if active != self.active:
            self.active = active
            self.accept(self.handle, active)
        if self.results is None or self.results.empty():
            return
        paths, error = self.results.get_nowait()
        self.results = None
        if not paths:
            messagebox.showinfo("이미지 OCR", error or "파일을 다시 넣어 주세요.", parent=self.app)
            return
        self.on_paths(paths)


def install_image_drop(app, on_paths=None, *, target=None) -> bool:
    """Enable Windows drops only on the visible image card. Other platforms keep paste/open."""
    if sys.platform != "win32":
        return False
    if vars(app).get("_image_drop") is not None:
        return True
    if target is None:
        target = vars(app).get("_book_cards", {}).get(2, {}).get("body")
    if target is None:
        return False
    drop = None
    try:
        drop = _DropTarget(app, target, on_paths or app._append_image_input)
        app._image_drop = drop  # pin the native callback until the target is destroyed
        target.bind("<Destroy>", drop.close, add="+")
        drop.poll()
        return True
    except (AttributeError, ImportError, OSError, TclError):
        if drop is not None:
            drop.close()
        return False
