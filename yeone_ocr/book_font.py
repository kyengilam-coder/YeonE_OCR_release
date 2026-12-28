"""본명조(Source Han Serif K Medium, SIL OFL 1.1): the typeface of the edited HWPX, installed for this user when it is missing."""
from __future__ import annotations

import os
from pathlib import Path
import shutil

FACE = "Source Han Serif K Medium"
FALLBACK = "함초롬바탕"                 # what 한글 shows where the typeface is not installed
FILE = Path(__file__).parent / "assets" / "fonts" / "SourceHanSerifK-Medium.otf"
_KEY = r"Software\Microsoft\Windows NT\CurrentVersion\Fonts"


def installed() -> bool:
    import winreg
    for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(root, _KEY) as key:
                for i in range(winreg.QueryInfoKey(key)[1]):
                    name, value, _type = winreg.EnumValue(key, i)
                    if name.startswith((FACE, "본명조 Medium")):
                        path = Path(str(value))
                        if (path if path.is_absolute() else Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / path).is_file():
                            return True
        except OSError:
            continue
    return False


def ensure(log=print) -> bool:
    """Whether the typeface can be used here. Installs it in the user's own font folder; no administrator rights."""
    if os.name != "nt" or os.environ.get("YEONE_OCR_NO_FONT_INSTALL"):
        return False
    try:
        if installed():
            return True
        import ctypes
        import winreg
        folder = Path(os.environ["LOCALAPPDATA"]) / "Microsoft" / "Windows" / "Fonts"
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / FILE.name
        if not target.is_file() or target.stat().st_size != FILE.stat().st_size:
            part = target.with_suffix(".part")
            shutil.copyfile(FILE, part)
            os.replace(part, target)
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _KEY) as key:
            winreg.SetValueEx(key, FACE + " (OpenType)", 0, winreg.REG_SZ, str(target))
        if ctypes.windll.gdi32.AddFontResourceW(str(target)):
            ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001D, 0, 0, 2, 1000, None)       # WM_FONTCHANGE
        log("본명조 글꼴을 이 Windows 사용자에게 설치했습니다. 한글이 열려 있으면 한 번 닫았다가 여세요.")
        return True
    except (OSError, KeyError, AttributeError) as exc:
        log(f"주의: 본명조 글꼴을 설치하지 못했습니다({type(exc).__name__}). 한글에서는 {FALLBACK}으로 보일 수 있습니다.")
        return False
