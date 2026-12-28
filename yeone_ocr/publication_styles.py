"""One semantic HWPX style per function, independent of the PDF scan scale."""
from __future__ import annotations

from lxml import etree

from .ai_document_edit import HH, HP, HC
from .book_font import FACE, FALLBACK
from .document_format import DEFAULTS, SCRIPTS
from .pdf_reflow import _add, _text_width, _bold_ref
from .pdf_sheets import _tab, GAP

# Roles measured on the page picture (page_structure), beside those read from the text.
LEFT_HEADS = {"왼 제목", "소제목", "작은 제목", "세부 제목"}
WIDE = {"차례 한 단", "차례 부류", "차례 하위", "색인 한 단", "서목 한 단", "새 차례 권", "새 차례 장", "새 차례 절"}
CHAPTERS = {"부록 제목", "장제목", "권제목", "차례 제목", "서목 제목", "색인 제목", "명단 제목", "판권 제목"}
STARTS = CHAPTERS | {"총서", "책 제목"}
LEADERS = WIDE | {"차례 상위", "차례 하위 항목", "차례 항목", "색인 항목", "서목 항목"}
SUBHEADS = {"부록 소제목", "약재명", "분류", "항목", "서목 분류", "색인 표제", "차례 상위", "차례 부류", "주석 표제", "차례 표제", "차례 분류", "색인 분류"} | LEFT_HEADS
STRONG = CHAPTERS | SUBHEADS | {"책 제목", "표지 제목", "새 차례 권"}
CENTER = STARTS | {"부록 소제목", "그림 설명", "그림 속 글자", "중앙 개요", "약재명", "분류", "표제 저자", "저자", "발행처", "서목 분류", "차례 표제"}
CENTER |= {"표 제목", "표지 제목", "표지 원제", "표지 발행처"}
COMPACT = LEADERS | {"참고문헌", "그림 설명", "그림 속 글자", "서목 항목", "서목 분류", "색인 표제", "차례 표제", "차례 분류", "색인 분류", "명단", "판권", "어휘"}


_GROUPS = {
    **dict.fromkeys(CHAPTERS, "chapter"),
    "책 제목": "title", "분류": "section", "부록 소제목": "section",
    "어휘": "note", "약재명": "item", "항목": "item", "왼 제목": "item", "소제목": "item", "작은 제목": "item", "세부 제목": "item", "주석": "note", "소문": "note",
    "약성 개요": "summary", "중앙 개요": "summary", "그림 설명": "caption", "표 제목": "caption", "인용": "quote",
    **dict.fromkeys(("차례 항목", "색인 항목", "서목 항목", "차례 하위", "차례 하위 항목", "차례 한 단", "색인 한 단", "서목 한 단",
                     "새 차례 권", "새 차례 장", "새 차례 절"), "toc"),
}
# Hancom's own meaning, the reverse of what the names say: BREAK_WORD moves whole words (어절) to the next line and
# stretches the justified line before, KEEP_WORD fills the line letter by letter (글자), as its own documents have it.
LETTERS, WORDS = "KEEP_WORD", "BREAK_WORD"
_BODY = {"본문", "계속", "해설", "원문", "번역문"}
# Running text fills its lines on both sides, as print does.
EVEN = _BODY | {"작은 본문", "큰 본문", "주석", "소문", "인용", "약성 개요"}
PAPER_MM = {"A4": (210, 297), "B5": (176, 250), "A5": (148, 210)}
_SIDES = ("left", "right", "top", "bottom")


def apply_paper(section, overrides):
    """Change only requested dimensions before fitting pictures, tables and leader tabs."""
    if not overrides or not ("paper" in overrides or any("margin_"+s in overrides for s in _SIDES)):
        return False
    from .hwpx_writer import HWPUNIT_PER_MM
    page = section.find(".//"+HP+"pagePr")
    if page is None or (margin := page.find(HP+"margin")) is None:
        raise ValueError("HWPX 용지 설정을 찾지 못했습니다.")
    if paper := overrides.get("paper"):
        width, height = PAPER_MM[paper]
        page.attrib.update({"width":str(round(width*HWPUNIT_PER_MM)), "height":str(round(height*HWPUNIT_PER_MM))})
    for side in _SIDES:
        if "margin_"+side in overrides:
            margin.set(side, str(round(overrides["margin_"+side]*HWPUNIT_PER_MM)))
    return True


class Appearance:
    """Shared, document-independent preview and typesetting rules."""
    def __init__(self, body_pt, line_percent, overrides, design=None):
        if design is None:
            from .publication_design import Design
            design = Design()
        self.overrides = overrides or {}
        self.body = round(self.overrides.get("body", body_pt)*100)
        self.leading = int(self.overrides.get("line", line_percent))
        self.indent = self.overrides.get("indent", design.indent)
        self.design = design
        # The basic page reserves 15 mm each for header and footer. Scale
        # only automatic title-page gaps, never entered paragraph spacing.
        sheet = {**DEFAULTS, **self.overrides}
        def usable_height(values):
            return PAPER_MM[values["paper"]][1] - values["margin_top"] - values["margin_bottom"] - 30
        self.title_scale = min(1, usable_height(sheet)/usable_height(DEFAULTS))

    def option(self, role, key, fallback=None):
        if role in _GROUPS:
            return self.overrides.get(_GROUPS[role]+"_"+key, fallback)
        if role in _BODY:
            return self.overrides.get(key, fallback)
        return fallback

    def face(self, role, language):
        if role in STRONG and language in ("hangul", "hanja") and "heading_"+language in self.overrides:
            return self.overrides["heading_"+language]
        fallback = "함초롬돋움" if role in STRONG and self.design.face=="고딕" else DEFAULTS[language]
        return self.overrides.get(language, fallback)

    def align(self, role):
        if role == "원문":
            return self.option(role, "align", "LEFT")          # verses: whole phrases, no stretched line
        fallback = ("CENTER" if role in CENTER or role == "발행지" else
                    "RIGHT" if role in ("서명", "날짜") else self.overrides.get("align", "JUSTIFY") if role in EVEN else "LEFT")
        return self.option(role, "align", fallback)

    def bold(self, role):
        return self.option(role, "bold", role in STRONG)

    def metrics(self, role):
        height, spacing, before, after = self._defaults(role)
        return (round(self.option(role, "pt", height/100)*100),
                int(self.option(role, "line", spacing)),
                round(self.option(role, "before", before/100)*100),
                round(self.option(role, "after", after/100)*100))

    def _defaults(self, role):
        b, design = self.body, self.design
        scale = b/1150
        chapter = round(design.chapter*scale)
        item = round(design.item*scale)
        small = round(design.small*scale)
        # height, leading in %, space before and after in hundredths of a pt
        if role in CHAPTERS:
            return {
                "권제목": (chapter+250, 155, 900, 1450),
                "명단 제목": (item+50, 145, 550, 500),
                "판권 제목": (b+50, 145, 550, 700),
            }.get(role, (chapter, 155, 800, 1450))
        if role in ("그림 설명","그림 속 글자"):
            return (small if role=="그림 설명" else max(850,small-100)), 105, 230, 400
        if role=="부록 소제목":
            return item, 155, 500, 850
        if role=="참고문헌":
            return b, self.leading, 0, 200
        if role in ("차례 항목","색인 항목","서목 항목"):
            return min(1100,max(950,b-50)), 172, 0, 90
        if role in ("새 차례 권", "새 차례 장", "새 차례 절"):
            return {"새 차례 권": (b+50, 150, 700, 120), "새 차례 장": (b, 150, 0, 60), "새 차례 절": (max(900, b-100), 145, 0, 30)}[role]
        if role in COMPACT:
            if role in SUBHEADS:
                return min(1200,b), 145, 360, 160
            # Keep a printed double column within the available page height.
            return min(1050, max(900, b-100)), 148, 0, 45
        return {
            "총서": (item, 150, 0, round(9500*self.title_scale)),
            "책 제목": (max(2800,chapter+1200), 155, 1500, round(4100*self.title_scale)),
            "표지 제목": (max(3000, chapter+1400), 150, 0, 900),
            "표지 원제": (item+200, 150, 400, 0),
            "표지 발행처": (item, 150, 0, 0),
            "표제 저자": (item, 165, 0, 250),
            "저자": (b, 155, 150, 450),
            "발행처": (item, 165, round(23300*self.title_scale), 120),
            "발행지": (b, 150, 0, 0),
            "분류": (min(chapter-100,item+150), 150, 1050, 510),
            "항목": (item, 150, 900, 290),
            "약재명": (item+100, 150, 900, 460),
            "중앙 개요": (b, 158, 0, 460),
            "약성 개요": (max(b-100,small), 155, 0, 390),
            "왼 제목": (item+100, 150, 800, 200),
            "소제목": (item, 150, 900, 260),
            "작은 제목": (b+100, 150, 700, 180),
            "세부 제목": (b, 150, 500, 120),
            "원문": (b+30, max(self.leading-5, 150), 520, 420),
            "번역문": (b, self.leading, 0, 480),
            "해설": (b, self.leading, 0, 260),
            "출전": (small, 150, 0, 160),
            **dict.fromkeys(("머리말 왼쪽", "머리말 오른쪽"), (max(850, small-100), 130, 0, 0)),
            "작은 본문": (max(small, b-150), self.leading, 0, 180),
            "큰 본문": (b+150, self.leading, 0, 240),
            "소문": (small, 155, 0, 200),
            "표 제목": (max(small, b-100), 145, 260, 120),
            "주석": (max(850,small-50), 145, 180, 100),
            "주석 표제": (small, 145, 400, 200),
            "인용": (max(b-60,small), 158, 180, 290),
            "어휘": (max(b-150,small), 150, 0, 60),
            "서명": (b, 155, 550, 0),
            "날짜": (b, 155, 100, 200),
        }.get(role, (b, self.leading, 0, 220))


class Styles(Appearance):
    def __init__(self, doc, args, design):
        super().__init__(getattr(args, "hwpx_body_pt", DEFAULTS["body"]),
                         getattr(args, "hwpx_line_percent", DEFAULTS["line"]),
                         getattr(args, "hwpx_document_format", None), design)
        self.doc = doc
        section = doc.archive.roots[doc.paragraphs[0].section]
        apply_paper(section, self.overrides)
        self.width = _text_width(doc, doc.paragraphs)
        self.names = {}
        self._fonts = {node.get("lang").lower(): node for node in doc.header.iter(HH+"fontface")}
        for lang, group in self._fonts.items():          # tables and notes in the typeface of the text
            for font in group.iter(HH+"font"):
                if font.get("face") == FALLBACK and lang not in self.overrides:
                    self._name(font, DEFAULTS.get(lang, FACE))
        self.get("본문")

    @staticmethod
    def _name(font, face):
        """With the typeface to show instead on a computer that does not have this one."""
        font.set("face", face)
        if face == FACE and font.find(HH+"substFont") is None:
            font.insert(0, etree.Element(HH+"substFont", face=FALLBACK, type="TTF", isEmbedded="0", binaryItemIDRef=""))

    def _font_ref(self, lang, face):
        # IDs are local to each language table, even for the same typeface.
        group = self._fonts[lang]
        for font in group.iter(HH+"font"):
            if font.get("face")==face:
                return font.get("id")
        new_id = str(1+max((int(f.get("id")) for f in group.iter(HH+"font")), default=-1))
        self._name(etree.SubElement(group, HH+"font", id=new_id, face=face, type="TTF", isEmbedded="0"), face)
        group.set("fontCnt", str(len(group.findall(HH+"font"))))
        return new_id

    def _typeface(self, char, role, *, explicit_only=False):
        ref = char.find(HH+"fontRef")
        for lang in SCRIPTS:
            if explicit_only and lang not in self.overrides and not (role in STRONG and "heading_"+lang in self.overrides):
                continue
            ref.set(lang, self._font_ref(lang, self.face(role,lang)))
        for key, tag in (("tracking", "spacing"), ("ratio", "ratio")):
            value = char.find(HH+tag)
            if value is not None and key in self.overrides:
                value.attrib.update(dict.fromkeys(SCRIPTS, str(round(self.overrides[key]))))
        if self.option(role,"bold") is False and (bold := char.find(HH+"bold")) is not None:
            char.remove(bold)

    def _sideline(self, prop):
        """A rule down the left side and a pale ground: the original text stands out from its translation."""
        fills = self.doc.header.find(".//"+HH+"borderFills")
        if fills is None or (border := prop.find(HH+"border")) is None:
            return
        fill = _add(fills, fills[0])
        for node in list(fill):
            if node.tag == HC+"fillBrush":
                fill.remove(node)
        fill.find(HH+"leftBorder").attrib.update({"type":"SOLID","width":"0.7 mm","color":"#7A8CA8"})
        brush = etree.SubElement(fill, HC+"fillBrush")
        etree.SubElement(brush, HC+"winBrush", faceColor="#F4F6FA", hatchColor="#999999", alpha="0")
        border.attrib.update({"borderFillIDRef":fill.get("id"),"offsetLeft":"567","offsetRight":"283",
                              "offsetTop":"142","offsetBottom":"142","connect":"1","ignoreMargin":"0"})

    @staticmethod
    def _paragraph(prop, spacing, **dimensions):
        for key, value in dimensions.items():
            if value is None:
                continue
            for margin in prop.iter(HC+key):
                factor = 2 if any(a.tag == HP+"default" for a in margin.iterancestors()) else 1
                margin.set("value", str(value*factor))
        if spacing is not None:
            for ls in prop.iter(HH+"lineSpacing"):
                ls.attrib.update({"type":"PERCENT","value":str(spacing)})

    def apply_specialized(self, rows, groups):
        """Keep native one/two/three-column styles and their own tabs and hanging indents."""
        aliases = {"제목":"장제목", "소제목":"분류", "분류 표제":"분류", "이어지는 본문":"계속",
                   "난외주":"주석", "주해":"주석"}
        accents = {}
        for row,(label,_) in zip(rows,groups,strict=True):
            name = row["style"]
            if not name.startswith("원본 "):
                continue
            label = label.removeprefix("오른쪽 ").removeprefix("가운데 ")
            role = aliases.get(label,label)
            refs = accents.setdefault((name,role), set())
            if self.option(role,"bold") is False:
                row.pop("_bold",None)
            elif "_bold" in row:
                refs.add(row["_bold"][0])
        chars = {c.get("id"): c for c in self.doc.header.iter(HH+"charPr")}
        for (name, role), refs in accents.items():
            style = self.doc.styles[name]
            prop = self.doc.properties[style.get("paraPrIDRef")]
            if align := self.option(role,"align"):
                prop.find(HH+"align").set("horizontal",align)
            base = style.get("charPrIDRef")
            for ref in refs | {base}:
                char = chars[ref]
                self._typeface(char, role, explicit_only=True)
                if (size := self.option(role,"pt")) is not None:
                    char.set("height",str(round(100*size)))
            if self.option(role,"bold"):
                style.set("charPrIDRef",_bold_ref(self.doc,name))
            dims = {}
            if role=="본문" and "indent" in self.overrides:
                dims["intent"] = round(self.indent*int(chars[base].get("height")))
            for field, key in (("before","prev"),("after","next")):
                if (value := self.option(role,field)) is not None:
                    dims[key] = round(100*value)
            self._paragraph(prop, self.option(role,"line"), **dims)

    def get(self, role):
        if role in self.names:
            return self.names[role]
        doc, b = self.doc, self.body
        base = doc.styles.get("문단-1")
        if base is None:
            base = next(iter(doc.styles.values()))
        name = "출판 " + role
        height, spacing, before, after = self.metrics(role)
        prop = _add(doc.para_props, doc.properties[base.get("paraPrIDRef")])
        prop.find(HH+"align").set("horizontal", self.align(role))
        prop.set("snapToGrid","0")
        intro = role in STRONG or role == "총서"
        for br in prop.iter(HH+"breakSetting"):
            br.attrib.update({"keepWithNext": str(int(intro or role == "표 제목")),
                              "keepLines": str(int(intro or role in COMPACT or role in ("서명","날짜"))),
                              "widowOrphan": str(int(not intro and role not in COMPACT)),
                              "pageBreakBefore": "0", "breakNonLatinWord": WORDS if self.align(role) == "CENTER" or role == "원문" and self.align(role) != "JUSTIFY" else LETTERS, "breakLatinWord": "BREAK_WORD"})
        inset = b if role in ("약성 개요","인용","주석","소문","서명","날짜") else 0
        indent = (round(self.indent*b) if role in ("본문","해설","작은 본문","큰 본문") else
                  -2*height if role=="참고문헌" else
                  -2*height if role == "어휘" else
                  -height if role in ("주석","차례 항목","차례 하위 항목","서목 항목","색인 항목") or role in WIDE else 0)
        if role in ("원문", "번역문"):
            inset, indent = b if role == "원문" else 0, 0
        if role == "어휘":
            inset = 0
        self._paragraph(prop,spacing,intent=indent,left={"새 차례 장": b, "새 차례 절": 5*b//2}.get(role, height*2 if role in ("차례 하위","차례 하위 항목","어휘") else inset),right=inset,prev=before,next=after)
        if role == "원문":
            self._sideline(prop)
            for br in prop.iter(HH+"breakSetting"):
                br.set("keepWithNext","1")               # never parted from the translation below
        if role in LEADERS:
            _tab(doc, prop, self.width if role in WIDE else (self.width-GAP)//2)
        doc.properties[prop.get("id")] = prop
        chars = doc.header.find(".//"+HH+"charProperties")
        char = _add(chars, next(c for c in chars if c.get("id")==base.get("charPrIDRef")))
        char.attrib.update({"height":str(height),"textColor":"#000000","shadeColor":"none"})
        if role in ("책 제목", "표지 제목", "표지 원제"):
            tracking = char.find(HH+"spacing")
            if tracking is not None:
                for language in ("hangul","hanja","japanese"):
                    tracking.set(language,"16")
        self._typeface(char, role)
        style = _add(doc.header.find(".//"+HH+"styles"),base)
        following = style if role in COMPACT - SUBHEADS or role=="본문" else doc.styles[self.names["본문"]]
        style.attrib.update({"name":name,"engName":name,"charPrIDRef":char.get("id"),
                             "paraPrIDRef":prop.get("id"),"nextStyleIDRef":following.get("id")})
        doc.styles[name] = style
        doc.style_names[style.get("id")] = name
        doc.header_changed = True
        self.names[role] = name
        if self.bold(role):
            style.set("charPrIDRef",_bold_ref(doc,name))
        return name
