"""Use the original artwork at book boundaries, with a separate OCR archive."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from pathlib import Path
from tempfile import NamedTemporaryFile

from .blocks import Block


def _artwork(page):
    """Prefer an editable title page unless the artwork fills nearly all of it."""
    import pymupdf

    longest = max(page.rect.width, page.rect.height)
    if longest <= 0:
        return False
    scale = 215 / longest
    preview = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY,
                              alpha=False, annots=False)
    if min(preview.width, preview.height) < 10:
        return False
    # Ignore antialiased edges and scanner borders when measuring contrast.
    data, pitch = preview.samples, preview.stride
    sample = b"".join(data[y * pitch + 2:(y + 1) * pitch - 2] for y in range(2, preview.height - 2))
    if not sample or sum(value < 220 for value in sample) < .97 * len(sample):
        return False
    # An empty dark scan/backing sheet should not become an illustrated page.
    mean = sum(sample) / len(sample)
    return sum((value - mean) ** 2 for value in sample) > 25 * len(sample)


def _image(page, n, folder):
    import pymupdf

    scale = min(240 / 72, 2600 / max(page.rect.width, page.rect.height))
    image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB,
                            alpha=False, annots=False)
    with NamedTemporaryFile(dir=folder, prefix=f"cover-{n}-", suffix=".jpg", delete=False) as f:
        f.write(image.tobytes("jpeg", jpg_quality=94))
    return Block(type="image", page=n, path=f.name, frac_w=.94, ratio=image.height / image.width,
                 layout={"publication_cover": True})


def _eligible(group, limit):
    if not group or any(b.type not in ("para", "heading") or b.anchors or b.memos
                        or b.layout.keys() & {"source_index", "source_contents"}
                        for b in group):
        return False
    return sum(len(b.text.strip()) for b in group) <= limit


def cover_blocks(blocks, args, originals, folder):
    """Return new blocks and the full OCR paragraphs displaced by page art.

    Only selected, contiguous, unprotected text on the first few or very last
    pages is eligible. A crop, table or memo anywhere preserves the whole page.
    Image files are used only for the duration of the caller's staging folder.
    """
    if (not blocks or not originals or not getattr(args, "pdf", None)
            or getattr(args, "no_page_breaks", False) or getattr(args, "display", "") == "simple"):
        return blocks, {}
    import pymupdf

    selected = {r["pdf_page"] for r in originals
                if r.get("pdf_page") and (r.get("merged") or {}).get("pdf_page", r["pdf_page"]) == r["pdf_page"]}
    positions = defaultdict(list)
    for i, block in enumerate(blocks):
        if block.page in selected:
            positions[block.page].append(i)
    archive = {}
    images = {}
    with pymupdf.open(args.pdf) as pdf:
        if len(pdf) < 20:
            return blocks, {}
        for n in (1, 2, 3, 4, len(pdf)):
            page_rows = positions.get(n)
            if not page_rows or page_rows[-1] - page_rows[0] + 1 != len(page_rows):
                continue
            group = [blocks[i] for i in page_rows]
            if not _eligible(group, 450 if n == len(pdf) else 250 if n == 1 else 120):
                continue
            page = pdf[n - 1]
            if not _artwork(page):
                continue
            images[n] = _image(page, n, Path(folder))
            archive[n] = "\n".join(b.text for b in group)

    if not images:
        return blocks, {}
    result = []
    after_cover = False
    for i, b in enumerate(blocks):
        if b.page in images:
            if i == positions[b.page][0]:
                result.append(images[b.page])
                after_cover = True
            continue
        if after_cover and b.type in ("para", "heading", "meta", "note", "report"):
            if not b.layout.get("page_break_before"):
                b = replace(b, layout=dict(b.layout, page_break_before=True))
            after_cover = False
        result.append(b)
    return result, archive
