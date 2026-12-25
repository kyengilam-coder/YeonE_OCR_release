"""Running heads: the book's title over the left pages, the chapter over the right ones, as print has them."""
from pathlib import Path
import re
import unicodedata

from lxml import etree

from .ai_document_edit import HH, HP
from .pdf_reflow import _add
from .publication_styles import CHAPTERS

LONGEST = 40
# What people add to the name of a scan: never part of a title.
_NOISE = re.compile(r"[\s_\-–·.,]*(?:[(\[（［【][^)\]）］】]*(?:\d\s*(?:쪽|p|mb)|\d{6,}|스캔|scan|ocr|세로|가로|번체|간체|원본|사본|복사|최종|수정|test|시험|copy|용량)[^)\]）］】]*[)\]）］】]"
                    r"|(?<![가-힣㐀-鿿A-Za-z])(?:ocr용?|scan(?:ned)?|test\d*용?|copy|스캔본?|원본|사본|복사본|최종본?|시험용|테스트용?|\d+\s*쪽|\d{6,}))[\s_\-–·.,]*$", re.I)
_LETTER = re.compile(r"[가-힣㐀-鿿豈-﫿]")


def title_of(path):
    """The title a file's name gives, or "" when it is only the name of a scan."""
    name = unicodedata.normalize("NFC", Path(path or "").stem)
    while (short := _NOISE.sub("", name)) != name:
        name = short
    name = re.sub(r"[\s_]+", " ", name).strip(" -–·.,")
    return name if len(_LETTER.findall(name)) >= 2 and len(name) <= LONGEST else ""


def _shorter(text):
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= LONGEST else text[:LONGEST - 1].rstrip() + "…"


def _style(styles, right):
    """A small line with a thin rule under it."""
    name = "머리말 오른쪽" if right else "머리말 왼쪽"
    known = "출판 " + name in styles.doc.styles
    style = styles.doc.styles[styles.get(name)]
    if not known:
        doc = styles.doc
        prop = doc.properties[style.get("paraPrIDRef")]
        prop.find(HH + "align").set("horizontal", "RIGHT" if right else "LEFT")
        fills = doc.header.find(".//" + HH + "borderFills")
        if fills is not None and len(fills) and (border := prop.find(HH + "border")) is not None:
            fill = _add(fills, fills[0])
            for node in list(fill):
                if etree.QName(node).localname == "fillBrush":
                    fill.remove(node)
            for side in ("left", "right", "top"):
                fill.find(HH + side + "Border").set("type", "NONE")
            fill.find(HH + "bottomBorder").attrib.update({"type": "SOLID", "width": "0.12 mm", "color": "#808080"})
            border.attrib.update({"borderFillIDRef": fill.get("id"), "offsetLeft": "0", "offsetRight": "0", "offsetTop": "0",
                                  "offsetBottom": "142", "connect": "0", "ignoreMargin": "0"})
    return style


class Heads:
    """Puts the controls into the paragraphs that open the text and its chapters."""

    def __init__(self, styles, title):
        roots = [root for name, root in styles.doc.archive.roots.items() if name != styles.doc.header_name]
        self.styles, self.title, self.number, self.started = styles, _shorter(title), 0, False
        self.on = not any(root.find(".//" + HP + "header") is not None for root in roots)     # a form brings its own
        page = next((p for root in roots for p in root.iter(HP + "pagePr")), None)
        margin = page.find(HP + "margin") if page is not None else None
        self.height = int(margin.get("header", 0)) if margin is not None else 0
        self.on = self.on and self.height >= 1500

    def _put(self, node, kind, attrib, text=None, right=False):
        run = etree.Element(HP + "run", charPrIDRef=node[0].get("charPrIDRef", "0"))
        made = etree.SubElement(etree.SubElement(run, HP + "ctrl"), HP + kind, attrib)
        if text is not None:
            style = _style(self.styles, right)
            box = etree.SubElement(made, HP + "subList", id="", textDirection="HORIZONTAL", lineWrap="BREAK", vertAlign="CENTER",
                                   linkListIDRef="0", linkListNextIDRef="0", textWidth=str(self.styles.width),
                                   textHeight=str(self.height), hasTextRef="0", hasNumRef="0")
            line = etree.SubElement(box, HP + "p", id="0", paraPrIDRef=style.get("paraPrIDRef"), styleIDRef=style.get("id"),
                                    pageBreak="0", columnBreak="0", merged="0")
            etree.SubElement(etree.SubElement(line, HP + "run", charPrIDRef=style.get("charPrIDRef")), HP + "t").text = text
        node.insert(0, run)

    def _head(self, node, side, text):
        self.number += 1
        self._put(node, "header", {"id": str(self.number), "applyPageType": side}, text, side == "ODD")

    def hide(self, node):
        """No head on the page of this paragraph."""
        if self.on and node.find(".//" + HP + "pageHiding") is None:
            self._put(node, "pageHiding", dict(hideHeader="1", hideFooter="0", hideMasterPage="0", hideBorder="0", hideFill="0", hidePageNum="0"))

    def paragraph(self, node, role, text, opens, over=()):
        """``opens``: only headings stand above it on its page, where print leaves the head out; ``over``: those."""
        if not self.on:
            return
        chapter = role in CHAPTERS and _shorter(text)
        if self.started and not chapter:
            return
        if not self.started:
            if not self.title and not chapter:
                return
            if self.title:
                self._head(node, "EVEN", self.title)
                if not chapter:
                    self._head(node, "ODD", self.title)
            self.started = True
        if chapter:
            for run in [r for other in over for r in other.findall(HP + "run")]:       # a volume and its first chapter: the chapter
                head = run.find(HP + "ctrl/" + HP + "header")
                if head is not None and (head.get("applyPageType") == "ODD" or not self.title):
                    run.getparent().remove(run)
            self._head(node, "ODD", chapter)
            if not self.title:
                self._head(node, "EVEN", chapter)
        if opens and not any(other.find(".//" + HP + "pageHiding") is not None for other in over):
            self.hide(node)
