"""긴 작업 동안 Windows가 절전으로 들어가지 않게 하고, 끝나면 작업 표시줄로 알린다."""
from contextlib import contextmanager
import sys

_CONTINUOUS, _SYSTEM_REQUIRED = 0x80000000, 0x00000001


def _kernel_state(flags) -> bool:
    if sys.platform != "win32":
        return False
    import ctypes
    call = ctypes.windll.kernel32.SetThreadExecutionState
    call.argtypes, call.restype = [ctypes.c_uint32], ctypes.c_uint32
    return bool(call(flags))


@contextmanager
def keep_awake(enabled=True):
    """The PC stays awake while the block runs on this thread; the screen may still turn off. The request
    belongs to the thread, so Windows drops it even if the program ends inside the block."""
    held = False
    if enabled:
        try:
            held = _kernel_state(_CONTINUOUS | _SYSTEM_REQUIRED)
        except (AttributeError, OSError):
            pass
    try:
        yield held
    finally:
        if held:
            try:
                _kernel_state(_CONTINUOUS)
            except (AttributeError, OSError):
                pass


def call_attention(window) -> bool:
    """Flash the taskbar button until the window is looked at, with the system's notice sound. Nothing is
    done when the person is already working in this window."""
    try:
        if window.focus_displayof() is not None:
            return False
    except Exception:            # a focus inside a dialog Tk does not know
        return False
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class Flash(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND), ("dwFlags", wintypes.DWORD),
                    ("uCount", wintypes.UINT), ("dwTimeout", wintypes.DWORD)]
    try:
        user32 = ctypes.windll.user32
        parent = user32.GetParent
        parent.argtypes, parent.restype = [wintypes.HWND], wintypes.HWND
        hwnd = parent(window.winfo_id()) or window.winfo_id()
        info = Flash(ctypes.sizeof(Flash), hwnd, 3 | 12, 0, 0)      # caption and button, until in front
        user32.FlashWindowEx(ctypes.byref(info))
        user32.MessageBeep(0x40)
        return True
    except (AttributeError, OSError, ValueError):
        return False
