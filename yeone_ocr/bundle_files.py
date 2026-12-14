"""Content-addressed, non-overwriting files for both image bundles and page reordering."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .runtime import safe_output_path


def _digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _stamp(path):
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def bundle_path(srcs, progress=None, *, compact=False):
    """Include every byte, the order and the names, independent of absolute paths or timestamps."""
    digest = hashlib.sha256()
    for i, path in enumerate(srcs, 1):
        digest.update(os.fsencode(path.name) + b"\0" + _digest(path).encode("ascii"))
        if progress:
            progress(i, len(srcs))
    key = digest.hexdigest()[:24]
    name = f"이미지모음-{key}.pdf"
    if not compact:
        descriptive = f"{srcs[0].stem}~{srcs[-1].stem} ({len(srcs)}장 {key}).pdf"
        if len(descriptive.encode("utf-8")) <= 195:
            name = descriptive
    return safe_output_path(srcs[0].with_name(name), srcs[0])


@dataclass(frozen=True)
class Draft:
    """Ownership of one freshly created append preview. Never inferred from a file name."""

    path: Path
    stamp: tuple

    def discard_if_unused(self, app):
        """Only retire our own intermediate after the next preview and settings have been saved."""
        from .gui import result_dir_for

        try:
            old = self.path
            if _stamp(old) != self.stamp or old.is_symlink() or result_dir_for(str(old)).exists():
                return
            # Do not retire a draft opened as a book in another tab or configured for later OCR.
            for tab in vars(app).get("_input_vars", {}).values():
                if tab.get("pdf") and Path(tab["pdf"].get()) == old:
                    return
            if vars(app).get("v_pdf2") and Path(app.v_pdf2.get()) == old:
                return
            pending = vars(app).get("cfg", {}).get("book_pending", {})
            if any(Path(key).is_relative_to(result_dir_for(str(old))) for key in (pending or {})):
                return
            old.unlink()
        except OSError:
            pass  # Open in another viewer or on a read-only volume. Keep the older preview.


def publish(base, build, check):
    """Verify the output fingerprint before reuse. A changed PDF gets a separate sibling.

    The filename carries both digests so a folder copied with its OCR work has no
    separate index to synchronize. Never overwrite an occupied name, even on a race.
    """
    base.parent.mkdir(parents=True, exist_ok=True)
    prefix = base.stem + "-"
    pattern = re.compile(r"(?:\d+-)?([a-f0-9]{24})\.pdf")
    for candidate in base.parent.iterdir():
        if not candidate.name.startswith(prefix):
            continue
        match = pattern.fullmatch(candidate.name[len(prefix):])
        if (match and not candidate.is_symlink() and candidate.is_file()
                and _digest(candidate)[:24] == match.group(1)):
            check()
            return candidate, False

    fd, name = tempfile.mkstemp(dir=base.parent, prefix=".yeone-bundle-", suffix=".part")
    os.close(fd)
    part = Path(name)
    try:
        build(part)
        key = _digest(part)[:24]
        check()
        index = 1
        while True:
            extra = "" if index == 1 else f"{index}-"
            target = base.with_name(f"{prefix}{extra}{key}.pdf")
            try:
                if os.name == "nt":
                    part.rename(target)  # Windows does not replace an existing file.
                else:
                    os.link(part, target)
                return target, True
            except FileExistsError:
                if not target.is_symlink() and target.is_file() and _digest(target)[:24] == key:
                    return target, False
                index += 1
    finally:
        part.unlink(missing_ok=True)


def make_bundle(srcs, append, notify):
    """One transaction used by file selection, clipboard paste and dropped images."""
    from .image_bundle import save_sources_as_pdf
    from .pdfio import save_images_as_pdf

    stamps = [_stamp(path) for path in srcs]

    def check():
        if stamps != [_stamp(path) for path in srcs]:
            raise ValueError("묶는 동안 원본이 변경됐습니다. 이미지를 다시 확인해 주세요.")

    def build(part):
        save = save_sources_as_pdf if append else save_images_as_pdf
        save(srcs, part, progress=lambda d, n: notify(("bundle", "prog", d, n)))

    base = bundle_path(srcs, lambda d, n: notify(("bundle", "hash", d, n)), compact=append)
    output, created = publish(base, build, check)
    draft = Draft(output, _stamp(output)) if append and created else None
    return output, created, draft
