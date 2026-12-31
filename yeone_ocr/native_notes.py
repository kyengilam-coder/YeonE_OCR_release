"""The notes at the foot of a printed page as footnotes of the new book.

The page of the new edition ends somewhere else than the printed one: a note that stays a paragraph is parted from its
place, or stands in the middle of a sentence. As a footnote of Hangul it follows the letter that calls it.

While the rows are planned a private character holds the place of the call, so that joining paragraphs never loses it."""
from __future__ import annotations

import re

from lxml import etree

from .ai_document_edit import HH, HP
from .page_entries import CIRCLED

_FIRST, _LAST = 0x100000, 0x1057FF      # plane 16: old Hangul and Hancom signs sit in the lower private planes
CALL = re.compile(f"[{chr(_FIRST)}-{chr(_LAST)}]")


def take(rows, notes):
    """Move the notes of one page out of its rows into ``notes``; False when a call and its note do not match one to one."""
    mine = [r for r in rows if r.get("_role") == "주석"]
    texts = ["".join(p["text"] for p in r["pieces"]).strip() for r in mine]
    if not mine or len(notes) + len(mine) > _LAST - _FIRST or any(t[:1] != CIRCLED[k] for k, t in enumerate(texts[:20])) or len(texts) > 20:
        return False
    body = [r for r in rows if r.get("_role") != "주석"]
    whole = "".join(p["text"] for r in body for p in r["pieces"])
    if any(whole.count(CIRCLED[k]) != 1 for k in range(len(texts))) or [c for c in whole if c in CIRCLED[:len(texts)]] != list(CIRCLED[:len(texts)]):
        return False
    if any((r.get("_leader") or any(p["id"] for p in r["pieces"])) and any(c in p["text"] for p in r["pieces"] for c in CIRCLED[:len(texts)]) for r in body):
        return False
    if CALL.search(whole) or any(any(c in p["text"] for p in r["pieces"] for c in CIRCLED[:len(texts)])
                                 and any(c in p["text"] for p in r["pieces"] for c in "\t\n") for r in body):
        return False                                      # a call beside a tab could not be set: the note stays a paragraph
    marks = {}
    for k, text in enumerate(texts):
        marks[ord(CIRCLED[k])] = chr(_FIRST + len(notes))
        notes.append((k + 1, text[1:].strip()))
    for row in body:
        for piece in row["pieces"]:
            piece["text"] = piece["text"].translate(marks)
    rows[:] = body
    return True


def plain(text):
    return CALL.sub("", text)


def place(styles, nodes, notes):
    """Turn every call in the paragraphs into the footnote itself. Returns how many were set."""
    if not notes:
        return 0
    style = styles.doc.styles[styles.get("각주")]
    count = 0
    for node in nodes:
        for run in list(node.findall(HP + "run")):
            for piece in list(run.findall(HP + "t")):
                if not CALL.search("".join(piece.itertext())):
                    continue
                if len(piece):                            # tabs and the like within: the call is left out, never the text
                    for part in piece.iter():
                        part.text, part.tail = plain(part.text or "") or None, plain(part.tail or "") or None
                    continue
                parts, calls = CALL.split(piece.text), CALL.findall(piece.text)
                if any(ord(c) - _FIRST >= len(notes) for c in calls):
                    continue                              # a sign of the book itself
                at = run.index(piece)
                run.remove(piece)
                for k, text in enumerate(parts):
                    if text:
                        etree.SubElement(run, HP + "t").text = text
                        run.insert(at, run[-1])
                        at += 1
                    if k < len(calls):
                        count += 1
                        run.insert(at, _footnote(style, *notes[ord(calls[k]) - _FIRST], count))
                        at += 1
    for root in styles.doc.archive.roots.values():
        for shape in root.iter(HP + "footNotePr"):        # ① again on every page, small and raised, as printed
            shape.find(HP + "autoNumFormat").attrib.update({"type": "CIRCLED_DIGIT", "prefixChar": "", "suffixChar": "", "supscript": "1"})
            shape.find(HP + "numbering").attrib.update({"type": "ON_PAGE", "newNum": "1"})
            line = shape.find(HP + "noteLine")
            if line is not None:
                line.attrib.update({"length": "14173", "type": "SOLID", "width": "0.12 mm", "color": "#606060"})
    return count


def _footnote(style, number, text, count):
    ctrl = etree.Element(HP + "ctrl")
    note = etree.SubElement(ctrl, HP + "footNote", number=str(number), suffixChar="0", instId=str(1_800_000_000 + count))
    sub = etree.SubElement(note, HP + "subList", id="", textDirection="HORIZONTAL", lineWrap="BREAK", vertAlign="TOP", linkListIDRef="0",
                           linkListNextIDRef="0", textWidth="0", textHeight="0", hasTextRef="0", hasNumRef="0")
    para = etree.SubElement(sub, HP + "p", id="0", paraPrIDRef=style.get("paraPrIDRef"), styleIDRef=style.get("id"),
                            pageBreak="0", columnBreak="0", merged="0")
    run = etree.SubElement(para, HP + "run", charPrIDRef=style.get("charPrIDRef"))
    auto = etree.SubElement(etree.SubElement(run, HP + "ctrl"), HP + "autoNum", num=str(number), numType="FOOTNOTE")
    etree.SubElement(auto, HP + "autoNumFormat", type="CIRCLED_DIGIT", userChar="", prefixChar="", suffixChar="", supscript="0")
    etree.SubElement(run, HP + "t").text = " " + text
    return ctrl


def by_letters(header):
    """Every paragraph style fills its lines letter by letter (줄 나눔 기준: 글자). True when one was changed."""
    changed = False
    for node in header.iter(HH + "breakSetting"):
        if node.get("breakNonLatinWord") == "BREAK_WORD":     # named the other way round (publication_styles.LETTERS)
            node.set("breakNonLatinWord", "KEEP_WORD")
            changed = True
    return changed
