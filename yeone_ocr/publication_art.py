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


def _plate(page):
    """Return the frame of a line-art plate, excluding the printed folio."""
    import numpy as np
    import pymupdf

    scale = 400 / max(1, page.rect.width)
    if not 1.1 <= page.rect.height / max(1, page.rect.width) <= 1.85:
        return None
    preview = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csGRAY,
                              alpha=False, annots=False)
    ink = np.frombuffer(preview.samples, dtype=np.uint8).reshape(preview.height,preview.width) < 199
    h,w = ink.shape
    ink[:int(h*.04)] = ink[int(h*.94):] = False
    ink[:,:int(w*.04)] = ink[:,int(w*.96):] = False
    if not .035 < ink.mean() < .31:
        return None
    if ink.mean(axis=0).max()<.31 or ink.mean(axis=1).max()<.53:
        return None
    x = np.flatnonzero(ink.mean(axis=0) > .225)
    y = np.flatnonzero(ink.mean(axis=1) > .38)
    if len(x)<2 or len(y)<2 or x[-1]-x[0] < w*.56 or y[-1]-y[0] < h*.29:
        return None
    # Preserve the entire printable area, including faint outer frame lines.
    return pymupdf.Rect(.035*w/scale, .035*h/scale, .965*w/scale, .94*h/scale)


def _plates(pdf, originals, positions, blocks):
    # Require neighbouring frames and very little text. Never substitute
    # protected objects or a page of normal running prose with a bitmap.
    candidates = {}
    for record in originals:
        n = record["pdf_page"]
        if not 1 <= n <= len(pdf) or record.get("_output_repairs") or record.get("mode")=="vertical":
            continue
        if record.get("source_row_layout")=="measured" or not record.get("merged"):
            continue
        rows = positions.get(n,[])
        if rows:
            group = [blocks[i] for i in rows]
            if (rows[-1]-rows[0]+1!=len(rows) or not _eligible(group,70)
                    or any(b.type=="heading" or b.text.count(".")>=2 for b in group)):
                continue
        elif any(r.get("kind") not in ("쪽번호","그림") for r in record["merged"].get("regions",[])):
            continue
        box = _plate(pdf[n-1])
        if box is not None:
            # The HWPX has its own folios. Exclude a detected printed number
            # only below the illustration and across a clear white gutter.
            from .automatic_output import _text
            for region in record["merged"].get("regions",[]):
                bounds = region.get("bbox")
                if (region.get("kind")!="쪽번호" or not _text(region).strip().isdigit()
                        or not bounds or len(bounds)!=4 or not isinstance(bounds[0],(float,int))
                        or not 880<=bounds[0]<=950):
                    continue
                page = pdf[n-1]
                y = page.rect.height*(bounds[0]-5)/1000
                gutter = page.get_pixmap(clip=(box.x0,y-2,box.x1,y),annots=False)
                if gutter.height and sum(i<180 for i in gutter.samples)<len(gutter.samples)*.005:
                    box.y1 = min(box.y1,y)
            candidates[n] = box
    return {n:box for n,box in candidates.items() if n-1 in candidates or n+1 in candidates}


def _image(page, n, folder, clip=None):
    import pymupdf

    scale = min(240 / 72, 2600 / max(page.rect.width, page.rect.height))
    image = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, colorspace=pymupdf.csRGB,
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

    Covers and contiguous framed plates qualify. A crop, table or memo
    anywhere preserves the whole page.
    Image files are used only for the duration of the caller's staging folder.
    """
    if (not blocks or not originals or not getattr(args, "pdf", None)
            or getattr(args, "no_page_breaks", False)
            or (getattr(args, "display", "") == "simple" and not getattr(args, "hwpx_publication", False))):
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
    gaps = defaultdict(list)
    with pymupdf.open(args.pdf) as pdf:
        if len(pdf) < 20:
            return blocks, {}
        if getattr(args,"hwpx_publication",False):
            for n,clip in _plates(pdf,originals,positions,blocks).items():
                if n not in selected:
                    continue
                art = _image(pdf[n-1],n,Path(folder),clip)
                if positions.get(n):
                    images[n] = art
                else:
                    # Page-number-only scans have no source paragraph.
                    i = next((i for i,b in enumerate(blocks) if b.page and b.page>n),len(blocks))
                    gaps[i].append(art)
                archive[n] = "\n".join(blocks[i].text for i in positions.get(n,[]))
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

    if not images and not gaps:
        return blocks, {}
    result = []
    after_cover = False
    for i, b in enumerate(blocks):
        if i in gaps:
            result.extend(gaps[i])
            after_cover = True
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
    result.extend(gaps.get(len(blocks),[]))
    return result, archive
