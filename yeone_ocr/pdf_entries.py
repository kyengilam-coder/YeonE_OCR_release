"""Numbered materia medica: paragraph boundaries and inline typography."""
from __future__ import annotations

import re

NUMBER = re.compile(r"(?<!\d)(\d{1,5})\s*[.．、](?!\d)")
NAME = re.compile(r"^(\d{1,5}\s*[.．、])\s*([一-鿿豈-﫿㐀-䶿]{1,9}?)\s*(?=味[一-鿿豈-﫿])")
NOTE = re.compile(r"^(?:臣.{1,8}謹按|.{1,9}(?:云|曰|按|注)[：:])")
ENTRY_ROLES = {"약물", "주해", "계속"}


def numbered_page(rows, selected):
    """Require a printed, indented number AND evidence in the matching text."""
    raw = "".join(p.text for p in selected).strip()
    left = min(r[0] for r in rows)
    printed = {int(m[1]) for x, _, _, h, t in rows
               if (m := NUMBER.match(t)) and x-left > h*.6}
    markers = list(NUMBER.finditer(raw))
    if not printed or not markers or len(markers) > len(printed)+1:
        return False
    if len(markers) == 1 and int(markers[0][1]) in printed:
        # Some entries start with an indication or nature rather than 味.
        rest = raw[markers[0].end():][:55]
        if re.search(r"無毒|有毒|[寒溫平熱],|[. ]主[一-鿿]", rest):
            return True
    if not all(int(m[1]) in printed for m in markers):
        return False
    return any(NAME.match(raw[m.start():]) for m in markers) or (
        len(markers) >= 2 and all(int(b[1]) == int(a[1])+1 for a,b in zip(markers,markers[1:]))
        and re.search(r"主[一-鿿]|一名|無毒|謹按", raw) is not None)


def entry_groups(groups):
    """Never let an alignment approximation move a digit to the preceding entry."""
    result = []
    for role, text in groups:
        for part in re.split(r"(?<!\d)(?=\d{1,5}\s*[.．、](?!\d))", text):
            part = part.strip()
            if not part:
                continue
            if NUMBER.match(part):
                kind = "약물"
            elif NOTE.match(part) or role == "주해":
                kind = "주해"
            elif not result:
                kind = "계속"
            else:
                # A tall line in the middle of the description is not a new title.
                before, prev = result[-1]
                result[-1] = (before, prev + (" " if prev.endswith((".", ",")) else "") + part)
                continue
            result.append((kind, part))
    return result


def format_entry(text):
    found = NAME.match(text)
    if found:
        return found[1] + " " + found[2] + " " + text[found.end():]
    return re.sub(r"^(\d{1,5}\s*[.．、])\s*", r"\1 ", text)


def name_span(text):
    found = NAME.match(text)
    return [found.span(2)] if found else []


def join_continuation(first, second):
    """Merge only adjoining, unpunctuated Han text split at a printed page edge."""
    role, head = first[-1]
    kind, tail = second[0]
    if (kind not in ("계속", "이어지는 본문") or role not in ("약물","주해","계속","본문","이어지는 본문")
            or not re.search(r"[一-鿿豈-﫿]$", head) or not re.match(r"[一-鿿豈-﫿]",tail)
            or NOTE.match(tail)):
        return None
    return first[:-1] + [(role, head+tail)] + second[1:]
