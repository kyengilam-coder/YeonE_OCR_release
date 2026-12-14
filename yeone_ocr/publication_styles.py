"""One semantic HWPX style per function, independent of the PDF scan scale."""
from __future__ import annotations

from .ai_document_edit import HH, HP, HC
from .pdf_reflow import _add, _text_width, _bold_ref
from .pdf_sheets import _tab, GAP

CHAPTERS = {"부록 제목", "장제목", "권제목", "차례 제목", "서목 제목", "색인 제목", "명단 제목", "판권 제목"}
STARTS = CHAPTERS | {"총서", "책 제목"}
LEADERS = {"차례 한 단", "차례 항목", "차례 상위", "색인 항목"}
SUBHEADS = {"부록 소제목", "약재명", "분류", "항목", "서목 분류", "색인 표제", "차례 상위", "주석 표제"}
STRONG = CHAPTERS | SUBHEADS | {"책 제목"}
CENTER = STARTS | {"부록 소제목", "그림 설명", "그림 속 글자", "중앙 개요", "약재명", "분류", "표제 저자", "저자", "발행처", "서목 분류", "색인 표제"}
COMPACT = LEADERS | {"참고문헌", "그림 설명", "그림 속 글자", "서목 항목", "서목 분류", "색인 표제", "명단", "판권"}


class Styles:
    def __init__(self, doc, args, design):
        self.doc = doc
        self.body = round(getattr(args, "hwpx_body_pt", 11.5)*100)
        self.leading = getattr(args, "hwpx_line_percent", 165)
        self.design = design
        self.width = _text_width(doc, doc.paragraphs)
        self.names = {}
        self.get("본문")

    def metrics(self, role):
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
        if role in COMPACT:
            if role in SUBHEADS:
                return min(1200,b), 145, 360, 160
            # Keep a printed double column within the available page height.
            return min(1050, max(900, b-100)), 148, 0, 45
        return {
            "총서": (item, 150, 0, 9500),
            "책 제목": (max(2800,chapter+1200), 155, 1500, 4100),
            "표제 저자": (item, 165, 0, 250),
            "저자": (b, 155, 150, 450),
            "발행처": (item, 165, 23300, 120),
            "발행지": (b, 150, 0, 0),
            "분류": (min(chapter-100,item+150), 150, 1050, 510),
            "항목": (item, 150, 900, 290),
            "약재명": (item+100, 150, 900, 460),
            "중앙 개요": (b, 158, 0, 460),
            "약성 개요": (max(b-100,small), 155, 0, 390),
            "소문": (small, 155, 0, 200),
            "주석": (max(850,small-50), 145, 180, 100),
            "주석 표제": (small, 145, 400, 200),
            "인용": (max(b-60,small), 158, 180, 290),
            "서명": (b, 155, 550, 0),
            "날짜": (b, 155, 100, 200),
        }.get(role, (b, self.leading, 0, 220))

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
        align = ("CENTER" if role in CENTER or role == "발행지" else
                 "RIGHT" if role in ("서명", "날짜") else "LEFT")
        prop.find(HH+"align").set("horizontal", align)
        prop.set("snapToGrid","0")
        intro = role in STRONG or role == "총서"
        for br in prop.iter(HH+"breakSetting"):
            br.attrib.update({"keepWithNext": str(int(intro)),
                              "keepLines": str(int(intro or role in COMPACT or role in ("서명","날짜"))),
                              "widowOrphan": str(int(not intro and role not in COMPACT)),
                              "pageBreakBefore": "0", "breakNonLatinWord": "BREAK_WORD", "breakLatinWord": "BREAK_WORD"})
        inset = b if role in ("약성 개요","인용","주석","소문","서명","날짜") else 0
        indent = (self.design.indent*b if role in ("본문","해설") else
                  -2*height if role=="참고문헌" else
                  -height if role in ("주석","차례 항목","서목 항목","색인 항목") else 0)
        for key, value in dict(intent=indent,left=inset,right=inset,prev=before,next=after).items():
            for margin in prop.iter(HC+key):
                factor = 2 if any(a.tag == HP+"default" for a in margin.iterancestors()) else 1
                margin.set("value", str(value*factor))
        for ls in prop.iter(HH+"lineSpacing"):
            ls.attrib.update({"type":"PERCENT","value":str(spacing)})
        if role in LEADERS:
            _tab(doc, prop, self.width if role=="차례 한 단" else (self.width-GAP)//2)
        doc.properties[prop.get("id")] = prop
        chars = doc.header.find(".//"+HH+"charProperties")
        char = _add(chars, next(c for c in chars if c.get("id")==base.get("charPrIDRef")))
        char.attrib.update({"height":str(height),"textColor":"#000000","shadeColor":"none"})
        if role == "책 제목":
            tracking = char.find(HH+"spacing")
            if tracking is not None:
                for language in ("hangul","hanja","japanese"):
                    tracking.set(language,"16")
        face = "함초롬돋움" if role in STRONG and self.design.face=="고딕" else "함초롬바탕"
        for font in doc.header.iter(HH+"fontface"):
            lang = font.get("lang","").lower()
            match = next((f for f in font if f.get("face")==face),None)
            if match is not None and lang in char.find(HH+"fontRef").attrib:
                char.find(HH+"fontRef").set(lang, match.get("id"))
        style = _add(doc.header.find(".//"+HH+"styles"),base)
        following = style if role in COMPACT - SUBHEADS or role=="본문" else doc.styles[self.names["본문"]]
        style.attrib.update({"name":name,"engName":name,"charPrIDRef":char.get("id"),
                             "paraPrIDRef":prop.get("id"),"nextStyleIDRef":following.get("id")})
        doc.styles[name] = style
        doc.style_names[style.get("id")] = name
        doc.header_changed = True
        self.names[role] = name
        if role in STRONG:
            style.set("charPrIDRef",_bold_ref(doc,name))
        return name
