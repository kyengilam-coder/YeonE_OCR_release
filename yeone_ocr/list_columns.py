"""Contents, indexes and book lists are set in the number of columns that suits them, not in the printed number.

Short entries in one wide column leave the page half empty and the page number far from its title: they run in two
columns. Entries that would break over and over in a narrow column run in one. No entry is moved or changed."""
from __future__ import annotations

from .page_structure import _entry, _length
from .publication_styles import GAP

LISTS = ("차례", "색인", "서목")
NARROW = {"차례 한 단": "차례 항목", "색인 한 단": "색인 항목", "서목 한 단": "서목 항목", "차례 부류": "차례 상위", "차례 하위": "차례 하위 항목"}
_WIDE = {"차례 항목": "차례 한 단", "색인 항목": "색인 한 단", "서목 항목": "서목 한 단"}
_KEEP = {"차례 제목", "색인 제목", "서목 제목", "차례 요약"}         # across the page, above the columns
FEW = 24                                                      # shorter lists fill no page: one column reads best


def _room(styles, role):
    """Glyphs of an entry that fit on one line of a half page, beside its page number."""
    return ((styles.width - GAP) / 2) / styles.metrics(role)[0] - (5 if role == "차례 하위 항목" else 3)


def choose(styles, pages):
    """{page: [group]} for the list pages whose columns change. ``pages``: [(page, kind, groups)] in order, all of one list."""
    entries = [(role, _entry(text)[0] if "\t" not in text else text.split("\t")[0]) for _n, _k, groups in pages
               for role, _c, _j, text in groups]
    if any(role == "차례 요약" for role, _ in entries):
        return {}
    single = [(NARROW[r], t) for r, t in entries if r in NARROW]
    double = [(r, t) for r, t in entries if r in _WIDE]
    if single and not double and len(single) >= FEW:
        over = [_length(t) / _room(styles, r) for r, t in single]
        if max(over) <= 2 and sum(o > 1 for o in over) <= 0.08 * len(over):
            return {n: [(NARROW.get(r, r), c if r in _KEEP else 2, j, t) for r, c, j, t in groups] for n, _k, groups in pages}
    if double and not single:
        over = [_length(t) / _room(styles, r) for r, t in double]
        if sum(o > 1 for o in over) > 0.4 * len(over):
            return {n: [(_WIDE.get(r, r), 1, j, t) for r, _c, j, t in groups] for n, _k, groups in pages}
    return {}


def runs(kinds):
    """[[page]] of neighbouring pages that hold one list. ``kinds``: {page: kind}."""
    out = []
    for n in sorted(kinds):
        if kinds[n] not in LISTS:
            continue
        if out and out[-1][-1] == n - 1 and kinds[n - 1] == kinds[n]:
            out[-1].append(n)
        else:
            out.append([n])
    return out
