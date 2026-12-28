"""Pages whose reading, or some lines of it, is not text at all: signs, lone digits and letters between characters the book never joins.

A local engine gives this for a page of drawings, stains or small print. No editing repairs it; the page has to be
read again from its image. Nothing is changed here, only named."""
from __future__ import annotations
import re
from collections import Counter

NOISE, NOISE_ALONE, STRANGE = .015, .04, .3                # share of the page's letters (in a book of a few pages); share of its letter pairs seen on no more than two pages
TANGLED, ODD, BOOK = 18, .45, 20       # letters in tangled runs; how strange such a run is; pages needed to know what is strange
MOST = .4                               # above this share of the book, the way of reading is the matter, not single pages
_RUN = re.compile("[가-힣\u3400-\u9fff\uf900-\ufaff]{9,}")
_HANGUL = re.compile("[가-힣]")
_WORD = re.compile("[가-힣\u3400-\u9fff\uf900-\ufaff]{2,}")
# Not ; : " or numbers as printed books set them: signs no book sets, and marks, single digits and scraps of capitals standing alone.
_STRAY = re.compile(r"[\\<>~^@|_&{}=#$]|(?<![^\s])[;:,.\-*'/]+(?![^\s])|(?<![^\s])\d(?![^\s])|(?<![A-Za-z])[A-Z]{1,3}(?![A-Za-z])")


def page_text(record) -> str:
    return "\n".join("".join(cell.get("text") or "" for p in region.get("paragraphs") or () for cell in p.get("columns") or ())
                     for region in ((record.get("merged") or {}).get("regions") or ()))


def read_by_ai(record) -> bool:
    """The document's text of this page is the AI's (local_first._record keeps "checks" only then)."""
    return "checks" in ((record.get("local_first") or {}).get("ai_page") or {})


def _tangled(text, strange) -> int:
    """Letters in long Korean runs without a space, made of joins the book has nowhere else: a few bad lines on a good page."""
    total = 0
    for run in _RUN.findall(text.replace("\n", "")):
        if len(_HANGUL.findall(run)) >= 3 and sum(strange(run[i:i + 2]) for i in range(len(run) - 1)) >= ODD * (len(run) - 1):
            total += len(run)
    return total


def unsettled(record) -> bool:
    """Read by the AI, but only for now: another plan read it, or its doubtful letters were not looked at."""
    page = (record.get("local_first") or {}).get("ai_page") or {}
    return read_by_ai(record) and bool(page.get("provisional") or page.get("check_failure"))


def garbled_pages(records, only=None) -> list[int]:
    """The PDF pages, in order, that only a local engine read and that came out as noise.

    Give the records of the whole book, so that what is strange in it can be told; ``only`` limits the answer."""
    texts = {r["pdf_page"]: page_text(r) for r in records}
    pairs = {n: [w[i:i + 2] for w in _WORD.findall(t.replace("\n", "")) for i in range(len(w) - 1)] for n, t in texts.items()}
    pages_with = Counter(pair for found in pairs.values() for pair in set(found))
    out = []
    for record in records:
        number = record["pdf_page"]
        letters = len("".join(texts[number].split()))
        if only is not None and number not in only or letters < 40 or read_by_ai(record) or not record.get("local_first"):
            continue
        found = pairs[number]
        if len(texts) >= BOOK and _tangled(texts[number], lambda pair: pages_with[pair] <= 2) >= TANGLED:
            out.append(number)
            continue
        strange = sum(pages_with[pair] <= 2 for pair in found) / len(found) if found else 1
        if len(_STRAY.findall(texts[number])) / letters >= (NOISE if len(texts) >= 5 else NOISE_ALONE) and strange >= STRANGE:
            out.append(number)
    return sorted(out)


def spans(numbers) -> str:
    """1, 2, 3, 7 -> "1-3, 7" """
    out = []
    for n in numbers:
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in out)
