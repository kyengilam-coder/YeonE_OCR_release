"""One bank of installed-font glyphs for every page Tesseract reads.

Drawing the bank (some 55,000 characters in two fonts) takes about twenty seconds of Python and used to be
repeated for every page. It depends on the fonts and the drawing libraries only, so it is drawn once per PC,
kept in the user's data folder, and shared, read-only, by the pages of a run. Fonts and tiles stay per page:
FreeType faces must not be used by two threads at once.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading

from . import glyph_verifier as glyph

_LOCK = threading.Lock()
_KEPT: dict = {}                     # key -> (matrix, labels) of the last fonts used


def _key(sources) -> str:
    import cv2
    import numpy
    from PIL import __version__ as pillow, features
    parts = [glyph.POLICY, glyph.CJK_RANGES, [(s["sha256"], s["face_index"]) for s in sources],
             pillow, features.version("freetype2"), cv2.__version__, numpy.__version__, 1]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()


def folder() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    return base / "YeonE_OCR" / "glyph-bank"


def _square(ink):
    """The 32x32 picture glyph_verifier._vector() makes, before it is scaled to unit length."""
    import cv2
    import numpy as np
    ink = glyph._trim(ink)
    if ink is None:
        return None
    h, w = ink.shape
    scale = 30 / max(h, w)
    small = cv2.resize(ink, (max(1, round(w*scale)), max(1, round(h*scale))), interpolation=cv2.INTER_AREA)
    h, w = small.shape
    square = np.zeros((32, 32), np.uint8)
    square[(32-h)//2:(32-h)//2+h, (32-w)//2:(32-w)//2+w] = small
    return square


def _draw(sources, check):
    """The pictures and characters of GlyphVerifier._build(), in its order."""
    import numpy as np
    from PIL import ImageFont
    capacity = len(sources) * sum(end-start for start, end in glyph.CJK_RANGES)
    squares, codes = np.empty((capacity, 1024), np.uint8), []
    for source in sources:
        path = Path(source["path"])
        if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError("Glyph font changed before recognition")
        font = ImageFont.truetype(str(path), 64, index=source["face_index"])
        missing = font.getmask(chr(0x10ffff), mode="L")
        missing = (missing.size, bytes(missing))
        for start, end in glyph.CJK_RANGES:
            for code in range(start, end):
                if not code % 256:
                    check()
                mask = font.getmask(chr(code), mode="L")
                if not all(mask.size) or (mask.size, bytes(mask)) == missing:
                    continue
                square = _square(np.asarray(mask, dtype=np.uint8).reshape(mask.size[1], mask.size[0]))
                if square is not None:
                    squares[len(codes)] = square.ravel()
                    codes.append(code)
        if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"]:
            raise ValueError("Glyph font changed during recognition")
    return squares[:len(codes)], np.asarray(codes, np.int32)


def _digest(squares, codes) -> str:
    return hashlib.sha256(codes.tobytes() + hashlib.sha256(squares).digest()).hexdigest()


def _load(path):
    import numpy as np
    try:
        with np.load(path, allow_pickle=False) as data:
            squares, codes = data["squares"], data["codes"]
            if (squares.dtype == np.uint8 and codes.dtype == np.int32 and squares.shape == (len(codes), 1024)
                    and str(data["digest"]) == _digest(squares, codes)):
                return squares, codes
    except Exception:                # missing, cut short or damaged: it is drawn again
        pass
    return None


def _save(path, squares, codes):
    import numpy as np
    part = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, part = tempfile.mkstemp(dir=path.parent, suffix=".part")
        with os.fdopen(handle, "wb") as stream:
            np.savez(stream, squares=squares, codes=codes, digest=np.array(_digest(squares, codes)))
        os.replace(part, path)
        for old in path.parent.glob("*.npz"):
            if old != path:
                old.unlink(missing_ok=True)
    except OSError:                  # a full or locked disk only costs the time of drawing it again
        if part:
            Path(part).unlink(missing_ok=True)


def _unit(squares):
    import numpy as np
    matrix = np.empty(squares.shape, np.float32)
    for index, square in enumerate(squares):
        vector = (square / 255).astype(np.float32)
        matrix[index] = vector / np.linalg.norm(vector)
    matrix.flags.writeable = False
    return matrix


def bank(sources, check=lambda: None):
    """(matrix, labels) for these fonts. Pages that ask together wait for one drawing and can still be stopped."""
    key = _key(sources)
    while not _LOCK.acquire(timeout=.2):
        check()
    try:
        if key not in _KEPT:
            path = folder() / f"{key[:32]}.npz"
            drawn = _load(path)
            if drawn is None:
                drawn = _draw(sources, check)
                _save(path, *drawn)
            _KEPT.clear()
            _KEPT[key] = _unit(drawn[0]), [chr(code) for code in drawn[1]]
        return _KEPT[key]
    finally:
        _LOCK.release()


def release():
    """Give the memory back when a run is over; the drawing stays on disk."""
    with _LOCK:
        _KEPT.clear()


class SharedVerifier(glyph.GlyphVerifier):
    def __init__(self, sources, check=lambda: None):
        super().__init__(sources)
        self._check = check

    def _build(self):
        self.matrix, self.labels = bank(self.sources, self._check)
