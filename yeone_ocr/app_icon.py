"""제목 표시줄·작업 표시줄의 전용 아이콘. GUI 시작 시 외부 패키지는 불필요하다."""
from pathlib import Path
import sys

ASSETS = Path(__file__).resolve().parent / "assets"
ICON_SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
APP_ID = "YeonE.OCR.Desktop"  # 버전이 바뀌어도 작업 표시줄의 같은 앱으로 인식한다.


def set_windows_app_id():
    if sys.platform == "win32":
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
    except (tk.TclError, OSError):
        if sys.platform == "win32":
            try:
                window.iconbitmap(default=str(ASSETS / "YeonE_OCR.ico"))
            except (tk.TclError, OSError):
                pass  # 아이콘이 누락된 배포에서도 본래 OCR 창은 열 수 있게 한다.
