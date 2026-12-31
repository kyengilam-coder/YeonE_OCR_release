"""Entries of a book of drugs and the notes at the foot of a page, told by the way they are written.

    NAME [屬]… [體]… [色]…      the name, then its qualities under bracketed one-letter labels, over several printed lines
    a paragraph about it
    (…)                         a remark in small type
    ① …                         the notes of the printed page, called by ① in the text

Nothing here changes a letter."""
from __future__ import annotations

import copy
import re

_HAN = "\u3400-\u9fff\uf900-\ufaff"
LABEL = re.compile(rf"[\[［]\s*([{_HAN}])\s*[\]］]")
_NAME = re.compile(rf"\s*([{_HAN}][{_HAN}\s·]{{0,11}}?)\s*(?=[①-⑳]?\s*[\[［]\s*[{_HAN}]\s*[\]］])")
_QUALITIES = set("屬属體体色氣气味性能力經经歸归功用主")
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
DOTS = r"[.…⋯·・．‥•∙⋅_\-─—\s]"
_DOUBTED_DOTS = re.compile(rf"\s*〔(?:疑\s*[:：])?{DOTS}*(?:/{DOTS}*)?〕\s*")


def plain_leaders(text):
    """Two readings that count the dots of a leader differently do not disagree about the text."""
    if "〔" not in text or not _DOUBTED_DOTS.search(text):
        return text
    return _DOUBTED_DOTS.sub(lambda m: "……" if re.search(r"[.…⋯·・‥_\-─—]", m[0]) else m[0], text)


def labels(text):
    return LABEL.findall(text)


def opens(text):
    """The name of an entry where the line begins one: 'NAME [屬]… [體]…', else ""."""
    match = _NAME.match(text)
    if not match or len("".join(match[1].split())) > 8:
        return ""
    found = labels(text[match.end():])
    return match[1] if len(set(found)) >= 3 or len(set(found) & _QUALITIES) >= 2 else ""


def qualities(text):
    """Is this the row of labelled qualities, or the part of it that begins with a label?"""
    found = labels(text)
    return bool(LABEL.match(text.strip())) and (len(set(found)) >= 3 or len(set(found) & _QUALITIES) >= 1 and len(found) >= 2)


def tidy(text):
    """One space before each label and one form of bracket."""
    return re.sub(r"\s+", " ", LABEL.sub(lambda m: f" [{m[1]}]", text)).strip()


def ended(text):
    return bool(re.search(r"[經经]\s*[。.]?$", text.strip()))


def footnotes(lines):
    """(lines of the text, [[lines of a note]]) of a page whose foot has notes ① ② …; ([all], []) without them."""
    begins = [k for k, l in enumerate(lines) if l.text.lstrip().startswith("①")]
    if not begins or not begins[-1]:
        return lines, []
    start = begins[-1]
    tail, body = lines[start:], "".join(l.text for l in lines[:start])
    if not all(l.small for l in tail):
        sizes = sorted(l.size for l in tail if l.placed)
        if not sizes or sizes[len(sizes) // 2] >= 0.93:
            return lines, []
    notes = []
    for line in tail:
        first = line.text.lstrip()[:1]
        if first in CIRCLED:
            if CIRCLED.index(first) != len(notes):
                return lines, []
            notes.append([line])
        else:
            notes[-1].append(line)
    if not tail[0].small and not all(body.count(CIRCLED[k]) == 1 for k in range(len(notes))):
        return lines, []                                     # a numbered list, called by nothing above it
    return lines[:start], notes


_HEADS = {"권제목", "장제목", "분류", "소제목", "작은 제목", "약재명", "항목", "왼 제목"}


def _bracketed(text):
    """Is the whole paragraph one remark in brackets?"""
    text, depth = text.strip(), 0
    for k, letter in enumerate(text):
        depth += (letter in "(（") - (letter in ")）")
        if depth <= 0:
            return k > 0 and k == len(text) - 1
    return False


def _runs_on(pages):
    """The labelled qualities of an entry go on over the page, whatever stands between: its notes, or a mark of the AI's."""
    for number, groups in pages.items():
        text = [g for g in pages.get(number - 1, ()) if g.role not in ("쪽머리", "주석", "각주")]
        head = next((g for g in groups if g.role != "쪽머리"), None)
        if head is None or head.joins or not text or head.role != "본문" or text[-1].role != "본문" or opens(head.text):
            continue
        if qualities(text[-1].text) and not ended(text[-1].text) and LABEL.match(head.text.strip()):
            head.joins, head.role, text[-1].role = True, "약성 개요", "약성 개요"


def agree(edited, book=False):
    """The AI's editing {page: [group]} set as the rest of the book is.

    A book that is nearly all originals, without a translation or a commentary, has none to frame. In a book of drugs a name over its qualities is the entry,
    a remark in brackets is small text of the entry and no note of the page."""
    pages = {n: edited[n] for n in sorted(edited)}
    groups = [g for page in pages.values() for g in page if g.role != "쪽머리"]
    letters = "".join(g.text for g in groups)
    framed, plain = (sum(len(g.text) for g in groups if g.role in roles) for roles in (("원문",), ("본문", "번역문", "인용")))
    if (book or framed > 9 * plain) and len(re.findall("[가-힣]", letters)) < 0.03 * len(re.findall(f"[가-힣{_HAN}]", letters)):
        for group in groups:
            if group.role in ("원문", "번역문"):
                group.role = "본문"
    if not book:
        return
    for group in groups:
        if group.role == "주석" and _bracketed(group.text):
            group.role = "작은 본문"
    text = [g for g in groups if g.role not in ("주석", "각주")]
    for group, below in zip(text, text[1:]):
        if group.role in _HEADS and len("".join(group.text.split())) <= 8 and below.role not in _HEADS and qualities(below.text):
            group.role, group.entry = "약재명", True
    before = None
    for group, below in zip(text, text[1:]):
        if group.role == "장제목" and getattr(below, "entry", False) and (before is None or before.role in ("책 제목", "권제목", "표제 저자", "서명")):
            group.role = "분류"                              # right under the title of the volume: no page of its own
        before = group
    _runs_on(pages)


def split(texts, groups, group_type, book=False):
    """(texts, groups): the name of an entry is its heading, its qualities stand below it as one paragraph.

    ``texts``: [(region index, text)] of the printed lines, which the lines of the groups count by."""
    out, cuts = [], {}
    for group in groups:
        name = opens(group.text) if group.role in ("본문", "작은 본문", "큰 본문", "소제목", "약재명", "항목") else ""
        if name and group.lines:
            line = group.lines[0]
            text = texts[line.index][1]
            match = _NAME.match(text)
            if match and "".join(match[1].split()) == "".join(name.split()) and line.index not in cuts:
                cuts[line.index] = match.end(1)
                head, rest = copy.copy(line), copy.copy(line)      # a measured line, or a piece of one the AI's editing made
                head.text, rest.text = match[1].strip(), text[match.end(1):].strip()
                rest.second = True
                if out and out[-1].role in ("약재명", "항목", "소제목", "왼 제목") and not opens(out[-1].text) and not getattr(out[-1], "entry", False):
                    out[-1].role = "분류"                    # right over an entry: what the entries below it are
                out.append(group_type("약재명", [head], "".join(name.split()) if len(name) < 6 else name.strip(), columns=group.columns))
                out[-1].entry = True
                out.append(group_type("약성 개요", [rest, *group.lines[1:]], tidy(group.text.strip()[len(name):]), columns=group.columns))
                continue
        if group.role in ("본문", "작은 본문", "큰 본문") and qualities(group.text):
            group.role, group.text = "약성 개요", tidy(group.text)
        elif book and group.role in ("본문", "큰 본문") and re.fullmatch(r"[（(].*[)）]", group.text.strip(), re.S):
            group.role = "작은 본문"
        out.append(group)
    if not cuts:
        return texts, out
    whole, place = [], {}
    for k, (region, text) in enumerate(texts):
        place[k] = len(whole)
        if k in cuts:
            whole += [(region, text[:cuts[k]]), (region, text[cuts[k]:])]
        else:
            whole.append((region, text))
    done = set()
    for group in out:
        for line in group.lines:
            if id(line) not in done:
                done.add(id(line))
                line.index = place[line.index] + int(getattr(line, "second", False))
    return whole, out
