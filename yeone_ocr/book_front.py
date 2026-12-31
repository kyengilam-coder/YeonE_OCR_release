"""The front of the new book: a cover with its title, and contents with the page numbers of this edition.

Runs on the typeset paragraphs, last of all. The number of an entry is a cross reference to the bookmark of its heading, so
Hangul keeps it right; the number written here is an estimate of the page until Hangul has laid the book out itself."""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path
from uuid import uuid4

from lxml import etree

from .ai_document_edit import HC, HH, HP
from .pdf_reflow import _add

PREFIX = "출판 "
LEVELS = {"권제목": 0, **dict.fromkeys(("장제목", "부록 제목", "서목 제목", "색인 제목", "명단 제목", "판권 제목"), 1), "분류": 2}
ENTRY = ("새 차례 권", "새 차례 장", "새 차례 절")
TITLE_PAGE = {"총서", "책 제목", "표제 저자", "저자", "발행처", "발행지"}
MOST_SECTIONS = 300
SET_ASIDE = "원본_차례.txt"
_UNSAFE = re.compile(r"[;?#\\:]")                      # signs with a meaning of their own in a field command
CONTENTS = re.compile(r"[<〈《\[【]?(?:總?目[次錄録录]|总目[录次]?|總目|內容目次|총?목[차록]|(?:제목)?차례|contents)[>〉》\]】]?", re.I)
_NUMBERS = re.compile(r"[\s\d〇○零一二三四五六七八九十百.,·…―—-]+")
_LETTER = re.compile(r"[가-힣㐀-鿿豈-﫿]")


def _text(node):
    return "".join("".join(t.itertext()) for t in node.findall(HP + "run/" + HP + "t"))


def _plain(text):
    return re.sub(r"\s+", " ", text).strip().rstrip(" .。·・…,，:：-–—")


# ---- where the pages end ------------------------------------------------------------------------------------------------

def _advance(c):
    if c == " ":
        return .26
    if "가" <= c <= "힣":
        return .966
    if ord(c) < 0x2000:
        return .33 if c in ".,:;'!|()[]-·" else .47 if c.isdigit() else .56
    return 1.0


class _Looks:
    """Dimensions of the paragraph and letter styles, in HWPUNIT (100 to the point)."""

    def __init__(self, header):
        self.sizes = {c.get("id"): int(c.get("height") or 1000) for c in header.iter(HH + "charPr")}
        self.props = {}
        for prop in header.iter(HH + "paraPr"):
            found = {}
            for node in prop.iter():
                if any(a.tag == HP + "default" for a in node.iterancestors()):
                    continue
                name = etree.QName(node).localname
                if name in ("intent", "left", "right", "prev", "next"):
                    found.setdefault(name, int(node.get("value") or 0))
                elif name == "lineSpacing":
                    found.setdefault("line", (node.get("type"), int(node.get("value") or 160)))
                elif name == "breakSetting":
                    found.setdefault("with_next", node.get("keepWithNext") == "1")
                    found.setdefault("whole", node.get("keepLines") == "1")
                elif name == "border":
                    found.setdefault("frame", int(node.get("offsetTop") or 0) + int(node.get("offsetBottom") or 0))
            self.props[prop.get("id")] = found

    def measure(self, node, width):
        """(space before, [line heights], space after, keep with the next, keep whole)"""
        look = self.props.get(node.get("paraPrIDRef"), {})
        letters, objects = [], []
        for run in node.findall(HP + "run"):
            size = self.sizes.get(run.get("charPrIDRef"), 1000)
            for child in run:
                if child.tag == HP + "t":
                    letters.extend((c, size) for c in "".join(child.itertext()) if c != "\n")
                elif (note := child.find(HP + "footNote")) is not None:      # it takes its lines off the same page
                    objects += [h for p in note.iter(HP + "p") for h in self.measure(p, width)[1]]
                elif (box := child.find(HP + "sz")) is not None:
                    objects.append(int(box.get("height") or 0))
        kind, value = look.get("line", ("PERCENT", 160))
        indent = look.get("intent", 0)
        room = max(2000, width - look.get("left", 0) - look.get("right", 0))
        first, rest = room - max(0, indent), room + min(0, indent)
        lines, used, tall = [], 0, 0
        for c, size in letters:
            step = _advance(c) * size
            if used and used + step > (rest if lines else first) and c != " " and c not in ".,。、」』)）":
                lines.append(tall)
                used = tall = 0
            used += step
            tall = max(tall, size)
        if used or not lines and not objects:
            lines.append(tall or 1000)
        lines = [h * value / 100 if kind == "PERCENT" else max(h, value) for h in lines]
        return look.get("prev", 0), objects + lines, look.get("next", 0) + look.get("frame", 0), look.get("with_next"), look.get("whole")


def paginate(nodes, header, width, height, gap=1800):
    """{paragraph element: its page, from 1}: an estimate of how Hangul breaks these paragraphs into pages."""
    looks = _Looks(header)
    pages, page, at, columns, top = {}, 1, 0.0, 1, 0.0
    measured = {}

    def size(node):
        if node not in measured:
            measured[node] = looks.measure(node, width if columns == 1 else (width - gap * (columns - 1)) // columns)
        return measured[node]

    for k, node in enumerate(nodes):
        for control in node.iter(HP + "colPr"):
            count = max(1, int(control.get("colCount") or 1))
            if count != columns:                          # columns are filled evenly: the height so far is shared among them
                if columns > 1:
                    at = top + (at - top) / columns
                columns, top = count, at
        room = top + (height - top) * columns
        if node.get("pageBreak") == "1" and k:
            page, at, top, room = page + 1, 0.0, 0.0, height * columns
        before, lines, after, with_next, whole = size(node)
        need = sum(lines) if whole else sum(lines[:2])
        if with_next:                                      # a chain of headings goes to the page of the text under it
            for other in nodes[k + 1:k + 5]:
                if other.get("pageBreak") == "1":
                    break
                b, more, a, chained, _w = size(other)
                need += after + b + sum(more[:2])
                if not chained:
                    break
        if at and at + before + need > room and need < height:
            page, at, top, room = page + 1, 0.0, 0.0, height * columns
        at += before if at else 0
        pages[node] = page
        for line in lines:
            if at + line > room * 1.004 and at:
                page, at, top, room = page + 1, 0.0, 0.0, height * columns
            at += line
        at += after
    return pages


# ---- the paragraphs -----------------------------------------------------------------------------------------------------

def _paragraph(styles, role, text, ids, page_break=False):
    style = styles.doc.styles[styles.get(role)]
    while (name := str(uuid4().int & 0x7FFFFFFF)) in ids:
        pass
    ids.add(name)
    node = etree.Element(HP + "p", id=name, paraPrIDRef=style.get("paraPrIDRef"), styleIDRef=style.get("id"),
                         pageBreak=str(int(page_break)), columnBreak="0", merged="0")
    run = etree.SubElement(node, HP + "run", charPrIDRef=style.get("charPrIDRef"))
    etree.SubElement(run, HP + "t").text = text
    return node


def _reference(node, bookmark):
    """The page of the bookmark, as Hangul stores 상호 참조 → 책갈피 → 쪽 번호. Returns the text that shows it."""
    char = node[0].get("charPrIDRef")
    if not bookmark:
        shown = etree.SubElement(etree.SubElement(node, HP + "run", charPrIDRef=char), HP + "t")
        return shown
    from hwpx.oxml.field_marks import field_type_id
    name, kind = str(uuid4().int & 0x7FFFFFFF), field_type_id("CROSSREF")
    begin = etree.SubElement(etree.SubElement(etree.SubElement(node, HP + "run", charPrIDRef=char), HP + "ctrl"), HP + "fieldBegin",
                             id=name, type="CROSSREF", name="", editable="0", dirty="0", zorder="-1", fieldid=kind, metaTag="")
    values = etree.SubElement(begin, HP + "parameters", cnt="8", name="")
    for tag, key, value in (("booleanParam", "Fiexde", "1"), ("integerParam", "Prop", "0"),          # the spelling is Hangul's own
                            ("stringParam", "Command", f"?{bookmark};6;0;1;0;"), ("stringParam", "RefPath", f"?{bookmark};"),
                            ("stringParam", "RefType", "TARGET_BOOKMARK"), ("stringParam", "RefContentType", "OBJECT_TYPE_PAGE"),
                            ("booleanParam", "RefHyperLink", "true"), ("stringParam", "RefOpenType", "HWPHYPERLINK_JUMP_CURRENTTAB")):
        etree.SubElement(values, HP + tag, name=key).text = value
    shown = etree.SubElement(etree.SubElement(node, HP + "run", charPrIDRef=char), HP + "t")
    etree.SubElement(etree.SubElement(etree.SubElement(node, HP + "run", charPrIDRef=char), HP + "ctrl"), HP + "fieldEnd",
                     beginIDRef=name, fieldid=kind)
    return shown


def _same_title(korean, chinese):
    """Is this the title in Chinese characters of the one in Hangul?"""
    try:
        import hanja
        read = hanja.translate(chinese, "substitution")
    except Exception:
        return False
    a, b = ("".join(_LETTER.findall(t)) for t in (korean, read))
    return bool(a and b) and SequenceMatcher(None, a, b).ratio() >= .7


def _rule(styles, role):
    """A thin line under the title."""
    doc = styles.doc
    prop = doc.properties[doc.styles[styles.get(role)].get("paraPrIDRef")]
    fills, border = doc.header.find(".//" + HH + "borderFills"), prop.find(HH + "border")
    if fills is None or not len(fills) or border is None:
        return
    fill = _add(fills, fills[0])
    for node in list(fill):
        if node.tag == HC + "fillBrush":
            fill.remove(node)
    for side in ("left", "right", "top"):
        fill.find(HH + side + "Border").set("type", "NONE")
    fill.find(HH + "bottomBorder").attrib.update({"type": "SOLID", "width": "0.4 mm", "color": "#404040"})
    border.attrib.update({"borderFillIDRef": fill.get("id"), "offsetLeft": "0", "offsetRight": "0", "offsetTop": "0",
                          "offsetBottom": "1134", "connect": "0", "ignoreMargin": "0"})


def _space(styles, role, before):
    doc = styles.doc
    styles._paragraph(doc.properties[doc.styles[styles.get(role)].get("paraPrIDRef")], None, prev=round(before))


def _cover(styles, nodes, role_of, title, width, height, ids):
    """[new paragraphs] to stand after the first one, or [] when the book opens with its own title page."""
    leading = []
    for node in nodes[1:]:
        role = role_of(node)
        if role not in TITLE_PAGE or node.get("pageBreak") == "1":
            break
        leading.append((node, role))
    if any(role == "책 제목" for _n, role in leading) or len(leading) > 6:
        return []
    printed = next((_plain(_text(n)) for n in nodes if role_of(n) == "책 제목"), "")
    title = title or printed
    if len(_LETTER.findall(title)) < 2:
        return []
    made = [_paragraph(styles, "표지 제목", title, ids)]
    chars = {c.get("id"): c for c in styles.doc.header.iter(HH + "charPr")}
    letters = chars[made[0][0].get("charPrIDRef")]
    while len(_Looks(styles.doc.header).measure(made[0], width)[1]) > 2 and int(letters.get("height")) > 1800:
        letters.set("height", str(int(letters.get("height")) - 200))
    _rule(styles, "표지 제목")
    if printed and re.sub(r"\s", "", printed) != re.sub(r"\s", "", title) and _same_title(title, printed):
        made.append(_paragraph(styles, "표지 원제", printed, ids))
    _space(styles, "표지 제목", .24 * height)
    if leading:                                            # the publisher and the like stand at the foot of the cover
        looks = _Looks(styles.doc.header)
        used = sum(b + sum(lines) + a for b, lines, a, *_ in (looks.measure(n, width) for n in [nodes[0], *made, *(n for n, _r in leading)]))
        first, role = next(((n, r) for n, r in leading if r in ("발행처", "발행지")), leading[0])
        style = styles.doc.styles[styles.get("표지 발행처")]
        own = looks.props.get(first.get("paraPrIDRef"), {}).get("prev", 0)
        _space(styles, "표지 발행처", max(0, height - used + own - 4500))
        first.set("styleIDRef", style.get("id"))
        first.set("paraPrIDRef", style.get("paraPrIDRef"))
        for run in first.findall(HP + "run"):
            run.set("charPrIDRef", style.get("charPrIDRef"))
        following = leading[-1][0].getnext()
    else:
        following = nodes[1] if len(nodes) > 1 else None
    if following is not None:
        following.set("pageBreak", "1")
    return made


def _old_contents(nodes, role_of):
    """(title paragraph, [entries of the printed contents]) near the front of the book, or (None, []).

    Only entries, and lines of nothing but numbers among them, are ever taken: any other text stays in the book."""
    key = lambda node: "".join(_LETTER.findall(re.split(r"[…·.]{2,}|\t", _text(node))[0]))
    for k, node in enumerate(nodes[:max(80, len(nodes) // 6)]):
        if role_of(node) != "차례 제목" or not CONTENTS.fullmatch("".join(_text(node).split())):
            continue
        entries, other = [], 0
        for j in range(k + 1, len(nodes)):
            here, role = nodes[j], role_of(nodes[j])
            after = role_of(nodes[j + 1]) if j + 1 < len(nodes) else ""
            if role.startswith("차례") and role != "차례 제목":
                entries.append(here)
                other = 0
            elif role == "차례 제목" and after.startswith("차례"):
                entries.append(here)                       # the list goes on under its title set again
            elif role in LEVELS and (after.startswith("차례") or after in LEVELS) and key(here) and any(
                    key(here) == key(n) for n in nodes[j + 1:] if role_of(n) in LEVELS):
                entries.append(here)                       # a volume or chapter as a line of the list: the real one comes later
            elif role in LEVELS or role in TITLE_PAGE or role == "차례 제목":
                break
            elif _NUMBERS.fullmatch(_text(here)):
                entries.append(here)
            else:
                other += 1
                if other > 4:
                    break
        if any(role_of(n).startswith("차례") for n in entries):
            return node, entries
    return None, []


def _movable(node):
    return not any(etree.QName(n).localname in ("secPr", "pic", "tbl", "footNote", "endNote", "newNum") for n in node.iter())


def _kept(old, folder, log):
    """The text of the printed contents goes to a file first. Without that file they stay in the book."""
    try:
        Path(folder, SET_ASIDE).write_text("새 차례로 바꾸면서 뺀 원본 차례의 판독 글입니다. 쪽 번호는 원본 책의 번호입니다.\n\n"
                                           + "\n".join(_text(n) for n in old) + "\n", encoding="utf-8")
        return True
    except (OSError, TypeError) as exc:
        log(f"주의: 원본 차례의 글을 저장하지 못해({type(exc).__name__}) 원본 차례를 그대로 둡니다.")
        return False


def _columns_at(nodes, node):
    """How many columns are in force where this paragraph stands."""
    count = 1
    for other in nodes:
        for control in other.iter(HP + "colPr"):
            count = max(1, int(control.get("colCount") or 1))
        if other is node:
            break
    return count


def _contents(styles, nodes, role_of, ids, folder, log):
    """(paragraph to stand before the list or None, [new paragraphs], [(entry, shown number, heading)], [removed paragraphs])"""
    heading, old = _old_contents(nodes, role_of)
    dropped = set(old)
    heads = [(n, LEVELS[r]) for n in nodes if (r := role_of(n)) in LEVELS and n not in dropped and _LETTER.search(_text(n))]
    if sum(level == 2 for _n, level in heads) > MOST_SECTIONS:
        heads = [h for h in heads if h[1] < 2]
    if len(heads) < 3 or old and len(heads) < .5 * len(old) or not all(map(_movable, old)) or old and not _kept(old, folder, log):
        return None                                        # a part of the book, or too few headings for a list of its own
    lowest = min(level for _n, level in heads)
    new, entries = [], []
    if heading is None:
        new.append(_paragraph(styles, "차례 제목", "차례", ids, True))
        taken = {mark.get("name") for n in nodes if n not in dropped for mark in n.iter(HP + "bookmark")}
        if any((name or "")[:1] in tuple("◆■●○·") for name in taken):
            from .hwpx_outline import put
            put(new[-1][0] if isinstance(new[-1], tuple) else new[-1], "◆ 목차", taken)
    before = None
    for node, level in heads:
        entry = _paragraph(styles, ENTRY[level - lowest], _plain(_text(node)), ids)
        etree.SubElement(entry[0][0], HP + "tab", width="4000", leader="3", type="2")
        mark = node.find(HP + "run/" + HP + "ctrl/" + HP + "bookmark")
        if mark is None and before is not None and node.getprevious() is before[0]:      # the name of the chapter above
            mark = before[1]
        before = node, mark
        name = mark.get("name") if mark is not None else ""
        entries.append((_reference(entry, "" if _UNSAFE.search(name) else name), node))
        new.append(entry)
    return heading, new, entries, old


def add(styles, args, title, log=print, *, whole=True):
    """Put the cover and the contents into the document. Returns (change in the number of paragraphs, report).

    ``whole``: a part of the book keeps its printed contents."""
    from .document_format import DEFAULTS
    from .source_lists import _columns
    doc = styles.doc
    wanted = {**DEFAULTS, **(getattr(args, "hwpx_document_format", None) or {})}

    def role_of(node):
        name = doc.style_names.get(node.get("styleIDRef"), "")
        return name.removeprefix(PREFIX) if name.startswith(PREFIX) else ""
    roots = [root for name, root in doc.archive.roots.items() if name != doc.header_name]
    listed = lambda: [n for root in roots for n in root if n.tag == HP + "p"]
    nodes = listed()
    page = roots[0].find(".//" + HP + "pagePr")
    if not (wanted["cover"] or wanted["contents"] and whole):
        return 0, {}
    if page is None or len(nodes) < 3 or _text(nodes[0]).strip() or nodes[0].find(HP + "run/" + HP + "secPr") is None:
        log("편집 정교화 · 양식의 첫 문단에 글이 있어 표지와 차례를 새로 만들지 않습니다.")
        return 0, {}
    margin = page.find(HP + "margin")
    height = int(page.get("height")) - sum(int(margin.get(k) or 0) for k in ("top", "bottom", "header", "footer"))
    ids = {n.get("id") for root in roots for n in root.iter(HP + "p")}
    count, report = len(nodes), {}
    made = _contents(styles, nodes, role_of, ids, getattr(args, "_aside_dir", None), log) if wanted["contents"] and whole else None
    cover = _cover(styles, nodes, role_of, title, styles.width, height, ids) if wanted["cover"] else []
    for node in reversed(cover):
        nodes[0].addnext(node)
    if cover:
        report["cover"] = _text(cover[0])
        log(f"편집 정교화 · 표지를 만들었습니다: {report['cover']}")
    if made:
        after, new, entries, old = made
        if after is None:
            after = cover[-1] if cover else nodes[0]
            while (following := after.getnext()) is not None and following.get("pageBreak") != "1" and (
                    role_of(following) in TITLE_PAGE | {"표지 발행처"}):
                after = following
        gone = set(old)
        following = next((n for n in after.itersiblings() if n.tag == HP + "p" and n not in gone), None)
        columns = _columns_at(listed(), following) if following is not None else 1
        for control in after.iter(HP + "colPr"):           # the new list runs over the whole width
            control.set("colCount", "1")
        for node in old:
            node.getparent().remove(node)
        for node in reversed(new):
            after.addnext(node)
        if following is not None:
            following.set("pageBreak", "1")
            if columns != _columns_at(listed(), following):
                _columns(following, columns, 1800)
        pages = paginate(listed(), doc.header, styles.width, height)
        for shown, target in entries:
            shown.text = str(pages[target])
        linked = sum(shown.getparent().getnext() is not None for shown, _target in entries)
        report.update(contents=len(entries), replaced=len(old))
        log(f"편집 정교화 · 차례 {len(entries)}항목을 새로 만들었습니다. 쪽 번호는 어림한 값이니 인쇄하기 전에 확인하세요."
            + (f" {linked}항목은 한글의 상호 참조로 넣었습니다." if linked else " 책갈피가 없어 번호는 저절로 바뀌지 않습니다.")
            + (f" 원본 차례의 글은 {SET_ASIDE}에 남겼습니다." if old else ""))
    return len(listed()) - count, report
