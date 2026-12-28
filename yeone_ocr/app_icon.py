"""제목 표시줄·작업 표시줄의 전용 아이콘. GUI 시작 시 외부 패키지는 불필요하다."""
from pathlib import Path
import sys

ASSETS = Path(__file__).resolve().parent / "assets"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
APP_ID = "YeonE.OCR.Desktop"  # 버전이 바뀌어도 작업 표시줄의 같은 앱으로 인식한다.


def _portable():
    """The single program file unpacks itself elsewhere; the installed program keeps its files beside it."""
    return getattr(sys, "frozen", False) and Path(getattr(sys, "_MEIPASS", ".")).resolve().parent != Path(sys.executable).resolve().parent


def set_windows_app_id():
    """From source, where the taskbar would show Python's icon, and installed, where the shortcuts carry the same id.

    The portable file has its own icon and no shortcuts of its own. With an explicit id Windows takes the button's icon from any shortcut of that id,
    also one left by an earlier copy whose icon file is gone (a blank document), and sets the button apart from the
    user's pin, which has no id. Without one the button belongs to the program's path, and so to its pin and shortcuts."""
    if sys.platform == "win32" and not _portable():
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
        except (AttributeError, OSError):
            pass


def apply_window_icon(window):
    """Title bar and taskbar icon for this window and every later window.

    Tk 8.6.15 on Windows can leave invalid class icon handles if iconbitmap and iconphoto
    both set the default. Register just one default, using the ICO only as a fallback."""
    import tkinter as tk
    try:
        images = tuple(tk.PhotoImage(master=window, file=str(ASSETS / f"app-icon-{size}.png"))
                       for size in ICON_SIZES)
        window.iconphoto(True, *images)
        window._app_icon_images = images
        if sys.platform == "win32":
            def shown(event):                       # the window's frame exists only once it is shown
                if event.widget is window and not hasattr(window, "_app_icon_handles"):
                    _set_taskbar_icon(window)
            window.bind("<Map>", shown, add="+")
    except (tk.TclError, OSError):
        if sys.platform == "win32":
            try:
                window.iconbitmap(default=str(ASSETS / "YeonE_OCR.ico"))
            except (tk.TclError, OSError):
                pass  # 아이콘이 누락된 배포에서도 본래 OCR 창은 열 수 있게 한다.


def _set_taskbar_icon(window):
    """Give the main window both of its icons from the ICO itself, as Windows reads them: the taskbar uses the large one."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32")
        user32.LoadImageW.restype = wintypes.HANDLE
        user32.LoadImageW.argtypes = (wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT, ctypes.c_int, ctypes.c_int, wintypes.UINT)
        user32.SendMessageW.restype = ctypes.c_ssize_t
        user32.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t)
        frame = int(window.wm_frame(), 16)
        handles = []
        for kind, metric in ((1, 11), (0, 49)):                    # ICON_BIG at SM_CXICON, ICON_SMALL at SM_CXSMICON
            size = user32.GetSystemMetrics(metric)
            handle = user32.LoadImageW(None, str(ASSETS / "YeonE_OCR.ico"), 1, size, size, 0x10)      # LR_LOADFROMFILE
            if handle:
                user32.SendMessageW(frame, 0x0080, kind, handle)   # WM_SETICON
                handles.append(handle)
        window._app_icon_handles = handles                          # they live as long as the program
        return len(handles) == 2
    except Exception:                                               # an icon never keeps the window from opening
        return False


def refresh_shortcut_icons(target=None, folders=None, store=None):
    """Point this program's own shortcuts (taskbar pin, Start menu, desktop) at the current artwork.

    Windows keeps the icon of a pinned program by the program's path, so replacing the program in place leaves
    the old artwork on the taskbar. An icon file named after its content is never in that cache. A shortcut to
    another program, or with an icon the user chose, is left alone. Returns the shortcuts that were changed."""
    if sys.platform != "win32" or (target is None and not getattr(sys, "frozen", False)):
        return []
    import hashlib
    import os
    target = Path(target or sys.executable)
    changed = []
    try:
        data = (ASSETS / "YeonE_OCR.ico").read_bytes()
        store = Path(store or Path.home() / ".yeone_ocr" / "icons")
        icon = store / f"YeonE_OCR-{hashlib.sha256(data).hexdigest()[:12]}.ico"
        links = [link for folder, pattern in (folders or _shortcut_folders()) for link in Path(folder).glob(pattern)]
        if not links:
            return []
        if not icon.is_file() or icon.read_bytes() != data:
            store.mkdir(parents=True, exist_ok=True)
            part = icon.with_suffix(f".{os.getpid()}.tmp")
            part.write_bytes(data)
            os.replace(part, icon)
        with _ShellLinks() as shell:
            for link in links:
                try:
                    if shell.set_icon(link, target, icon):
                        changed.append(link)
                except OSError:
                    continue                        # one unreadable or protected shortcut
    except (OSError, AttributeError, ValueError):
        pass                                        # 아이콘 때문에 앱이 멈추지 않게 한다.
    return changed


def refresh_shortcut_icons_later():
    """At start-up, away from the window: a slow or redirected desktop folder must not hold it up."""
    if sys.platform == "win32" and getattr(sys, "frozen", False):
        import threading
        threading.Thread(target=refresh_shortcut_icons, daemon=True, name="shortcut-icons").start()


def _shortcut_folders():
    import ctypes
    import os
    folders = [(Path(os.environ["APPDATA"]) / "Microsoft/Internet Explorer/Quick Launch/User Pinned/TaskBar", "*.lnk")] \
        if os.environ.get("APPDATA") else []
    # The Start menu's programs with their folders; the desktop itself only (it can hold a whole library).
    for number, pattern in ((0x02, "**/*.lnk"), (0x10, "*.lnk")):       # CSIDL_PROGRAMS, CSIDL_DESKTOPDIRECTORY (follows OneDrive)
        path = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, number, None, 0, path) == 0:
            folders.append((Path(path.value), pattern))
    return [(folder, pattern) for folder, pattern in folders if folder.is_dir()]


def _own_icon(value, target):
    """Whether a shortcut's icon is ours to replace: none set, the program's own, or one this program placed."""
    import ntpath
    if not value:
        return True
    name = ntpath.basename(value).lower()
    return ntpath.normcase(value) == ntpath.normcase(str(target)) or (name.startswith("yeone_ocr") and name.endswith((".ico", ".exe")))


class _ShellLinks:
    """IShellLinkW through ctypes: load a shortcut, change only its icon, save. Everything else in it stays."""

    def __enter__(self):
        import ctypes
        self.ole = ctypes.OleDLL("ole32")
        self.started = ctypes.windll.ole32.CoInitializeEx(None, 2) in (0, 1)
        return self

    def __exit__(self, *_):
        if self.started:
            import ctypes
            ctypes.windll.ole32.CoUninitialize()     # returns nothing: not through OleDLL, which reads a result code

    @staticmethod
    def _call(pointer, index, *args, types=()):
        import ctypes
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        return ctypes.WINFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p, *types)(table[index])(pointer, *args)

    @staticmethod
    def _release(pointer):
        import ctypes
        table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(table[2])(pointer)

    def _open(self, path=None, writable=False):
        import ctypes
        import uuid
        guid = lambda text: ctypes.create_string_buffer(uuid.UUID(text).bytes_le, 16)
        link, file = ctypes.c_void_p(), ctypes.c_void_p()
        self.ole.CoCreateInstance(guid("00021401-0000-0000-C000-000000000046"), None, 1,
                                  guid("000214F9-0000-0000-C000-000000000046"), ctypes.byref(link))
        try:
            self._call(link, 0, guid("0000010B-0000-0000-C000-000000000046"), ctypes.byref(file),
                       types=(ctypes.c_void_p, ctypes.c_void_p))
            if path is not None:
                self._call(file, 5, str(path), 2 if writable else 0, types=(ctypes.c_wchar_p, ctypes.c_ulong))
        except OSError:
            self._release(link)
            if file:
                self._release(file)
            raise
        return link, file

    def read(self, path, opened=None):
        """(target, icon file, icon index)"""
        import ctypes
        link, file = opened or self._open(path)
        try:
            text = ctypes.create_unicode_buffer(1024)
            self._call(link, 3, text, 1024, None, 0, types=(ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong))
            target = text.value
            index = ctypes.c_int()
            self._call(link, 16, text, 1024, ctypes.byref(index), types=(ctypes.c_wchar_p, ctypes.c_int, ctypes.c_void_p))
            return target, text.value, index.value
        finally:
            if opened is None:
                self._release(file)
                self._release(link)

    def create(self, path, target):
        """A plain shortcut (used by the tests)."""
        import ctypes
        link, file = self._open()
        try:
            self._call(link, 20, str(target), types=(ctypes.c_wchar_p,))
            self._call(file, 6, str(path), 1, types=(ctypes.c_wchar_p, ctypes.c_int))
        finally:
            self._release(file)
            self._release(link)

    def set_icon(self, path, target, icon):
        import ctypes
        import ntpath
        same = lambda a, b: ntpath.normcase(ntpath.normpath(a)) == ntpath.normcase(ntpath.normpath(str(b)))
        found, current, _ = self.read(path)
        if not found or (current and same(current, icon)) or not _own_icon(current, target):
            return False
        if not same(found, target) and not (current and ntpath.basename(found).lower().startswith("yeone_ocr")
                                            and "%" not in current and Path(Path(current).anchor).exists()
                                            and not Path(current).exists()):
            return False                             # another copy of this program is touched only where its icon file is gone
        link, file = self._open(path, writable=True)
        try:
            self._call(link, 17, str(icon), 0, types=(ctypes.c_wchar_p, ctypes.c_int))
            self._call(file, 6, str(path), 1, types=(ctypes.c_wchar_p, ctypes.c_int))
        finally:
            self._release(file)
            self._release(link)
        ctypes.windll.shell32.SHChangeNotify(0x2000, 0x1005, ctypes.c_wchar_p(str(path)), None)      # SHCNE_UPDATEITEM, by path
        return True
