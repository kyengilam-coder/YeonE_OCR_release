"""상단의 펼친 책·스캔 로고로 앱 아이콘 SVG/PNG/ICO를 재생성한다. 외부 패키지 불필요.

저장소 루트에서 python tools/build_app_icon.py. GUI는 생성된 파일만 읽는다.
"""
from __future__ import annotations
import base64
from pathlib import Path
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from yeone_ocr.app_icon import ICON_SIZES
from yeone_ocr.gui_art import blend, brand_pixels, png_b64

DEST = ROOT / "yeone_ocr" / "assets"
NAV, SEAL, GLOW = "#0D1930", "#007865", "#38efcc"

SVG = f'''<svg xmlns="http://www.w3.org/2000/svg" width="256" height="256" viewBox="0 0 40 40">
  <title>연어OCR — 펼친 책 스캔</title>
  <rect width="40" height="40" rx="8" fill="{NAV}"/>
  <g transform="translate(4 4)">
    <path fill="{GLOW}" d="M0 10V5A4 4 0 0 1 4 1H8V3.25H4A1.75 1.75 0 0 0 2.25 5V10Z
      M32 10V5A4 4 0 0 0 28 1H24V3.25H28A1.75 1.75 0 0 1 29.75 5V10Z
      M0 22V27A4 4 0 0 0 4 31H8V28.75H4A1.75 1.75 0 0 1 2.25 27V22Z
      M32 22V27A4 4 0 0 1 28 31H24V28.75H28A1.75 1.75 0 0 0 29.75 27V22Z
      M0 14H32V16H0Z"/>
    <path fill="#ffffff" d="M4.5 6Q9.75 6 15 9V13.25H4.5Z M17 9Q22.25 6 27.5 6V13.25H17Z"/>
    <path fill="{blend('#ffffff', GLOW, 0.32)}" d="M4.5 16.75H15V23Q9.75 20 4.5 20Z M17 16.75H27.5V20Q22.25 20 17 23Z"/>
    <path fill="{blend(SEAL, GLOW, 0.65)}" d="M4.5 21.5Q9.75 21.5 15 24.5V26.5Q9.75 23.5 4.5 23.5Z
      M17 24.5Q22.25 21.5 27.5 21.5V23.5Q22.25 23.5 17 26.5Z"/>
  </g>
</svg>
'''


def dib(rows):
    """32-bit BMP (DIB) icon image: BITMAPINFOHEADER, bottom-up BGRA rows, 1-bit AND mask.

    Tk's `wm iconbitmap` reads only DIB entries. A PNG-compressed entry makes it fall back to
    the shell's generic file icon (a blank document on the title bar and taskbar)."""
    size = len(rows)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    color = b"".join(bytes((b, g, r, a)) for row in reversed(rows) for r, g, b, a in row)
    stride = (size + 31) // 32 * 4
    mask = bytearray()
    for row in reversed(rows):
        bits = bytearray(stride)
        for x, (_, _, _, a) in enumerate(row):
            if a == 0:
                bits[x // 8] |= 0x80 >> (x % 8)
        mask += bits
    return header + color + bytes(mask)


def main():
    DEST.mkdir(parents=True, exist_ok=True)
    (DEST / "app-icon.svg").write_text(SVG, encoding="utf-8", newline="\n")
    frames = []
    for size in ICON_SIZES:
        rows = brand_pixels(size, SEAL, GLOW, tile=NAV)
        (DEST / f"app-icon-{size}.png").write_bytes(base64.b64decode(png_b64(size, size, rows)))
        frames.append((size, dib(rows)))
    # Every size as a BMP entry: the window and taskbar icon set through Tk's iconbitmap and the
    # PyInstaller executable resource both read it (PNG entries break the Tk path).
    offset = 6 + 16 * len(frames)
    directory = []
    for size, data in frames:
        directory.append(struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset))
        offset += len(data)
    icon = struct.pack("<HHH", 0, 1, len(frames)) + b"".join(directory) + b"".join(data for _, data in frames)
    (DEST / "YeonE_OCR.ico").write_bytes(icon)
    print(f"Saved SVG, {len(frames)} PNG sizes, and ICO to {DEST}")


if __name__ == "__main__":
    main()
