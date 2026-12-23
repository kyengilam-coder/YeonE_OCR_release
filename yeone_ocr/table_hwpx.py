"""Native tables with the printed column widths, merged cells, rules and shading (page_tables)."""
from __future__ import annotations

HP = "{http://www.hancom.co.kr/hwpml/2011/paragraph}"
HH = "{http://www.hancom.co.kr/hwpml/2011/head}"
UNIT = 7200 / 25.4                                       # per mm
STYLE = "표 글"
MARGIN = 283, 113                                        # inside a cell, sides and top


class Tables:
    def __init__(self, doc, look, body_pt, width_mm, height_mm=200):
        self.doc, self.look, self.body, self.width = doc, look, body_pt, round(width_mm * UNIT)
        self.tall = height_mm * UNIT
        self.header = doc.oxml.headers[0]
        self.fills, self.paras, self.chars, self.style = {}, {}, {}, None

    def _char(self, height, base):
        if height not in self.chars:
            self.chars[height] = self.doc.oxml.ensure_run_style(base_char_pr_id=base, size=height / 100)
        return self.chars[height]

    def _para(self, align):
        if align not in self.paras:
            self.paras[align] = self.header.ensure_paragraph_format(
                base_para_pr_id=0, alignment=align, line_spacing_percent=130, heading={"type": "NONE"},
                break_setting={"breakNonLatinWord": "BREAK_WORD", "breakLatinWord": "KEEP_WORD", "widowOrphan": False})
        return self.paras[align]

    def _holder(self, align, small):
        """The paragraph that carries a table: room around one that stands in the text like a glyph."""
        key = align, "small" if small else "large"
        if key not in self.paras:
            room = {"prev": 283, "next": 567} if small else {"prev": 0, "next": 0}
            self.paras[key] = self.header.ensure_paragraph_format(
                base_para_pr_id=0, alignment=align, line_spacing_percent=100, heading={"type": "NONE"},
                margins={"intent": 0, "left": 0, "right": 0, **room})
        return self.paras[key]

    def _border(self, edges, fill, slash):
        key = tuple(edges), fill, slash
        if key not in self.fills:
            from copy import deepcopy
            # Any border fill of the document serves as the pattern; ids run on.
            ref = self.doc.ensure_border_fill(border_color="#000000", border_width="0.12 mm", fill_color=fill or None)
            node = next(n for n in self.header.element.iter(HH + "borderFill") if n.get("id") == str(ref))
            group = node.getparent() if hasattr(node, "getparent") else self.header.element.find(".//" + HH + "borderFills")
            new = deepcopy(node)
            new.set("id", str(1 + max(int(n.get("id")) for n in group)))
            for name, edge in zip(("left", "right", "top", "bottom"), edges):
                border = new.find(HH + name + "Border")
                border.attrib.update({"type": "SOLID" if edge else "NONE", "width": "0.4 mm" if edge == 2 else "0.12 mm", "color": "#000000"})
            for name, mark in (("slash", "/"), ("backSlash", "\\")):
                node = new.find(HH + name)
                if node is not None:
                    node.set("type", "CENTER" if slash == mark else "NONE")
            diagonal = new.find(HH + "diagonal")
            if diagonal is not None:
                diagonal.attrib.update({"type": "SOLID", "width": "0.12 mm", "color": "#000000"})
            group.append(new)
            group.set("itemCnt", str(len(group)))
            self.header.mark_dirty()
            self.fills[key] = new.get("id")
        return self.fills[key]

    def add(self, block):
        from .grades import styled_runs
        spec = block.layout["table"]
        rows, columns = len(spec["heights"]), len(spec["widths"])
        width = round(self.width * min(1, spec["share"]))
        widths = _shares(spec["widths"], width)
        height = self._size(spec, width)
        line = height * 1.3
        base = self.look.base["char"] if isinstance(getattr(self.look, "base", None), dict) else 0
        char = self._char(height, base)
        if self.style is None:
            self.style = self.header.ensure_style(STYLE, style_type="PARA", para_pr_id_ref=self._para("LEFT"), char_pr_id_ref=char, next_style_id_ref=0)
        heights = [max(line + 2 * MARGIN[1], min(4, h) * height * .75) for h in spec["heights"]]
        cells = {(c["row"], c["column"]): c for c in spec["cells"]}
        for (i, j), cell in cells.items():
            if cell["rows"] == 1:
                heights[i] = max(heights[i], self._need(block.rows[i][j], sum(widths[j:j + cell["columns"]]), height, line, cell["slash"]))
        for (i, j), cell in cells.items():
            if cell["rows"] > 1:
                lack = self._need(block.rows[i][j], sum(widths[j:j + cell["columns"]]), height, line, cell["slash"]) - sum(heights[i:i + cell["rows"]])
                if lack > 0:
                    heights[i + cell["rows"] - 1] += lack
        heights = [round(h) for h in heights]
        small = sum(heights) <= .4 * self.tall
        table = self.doc.add_table(rows, columns, width=width, height=sum(heights), para_pr_id_ref=self._holder("CENTER" if spec.get("middle") else "LEFT", small))
        node = table.element
        node.set("repeatHeader", str(int(bool(spec["header"]))))
        node.set("pageBreak", "NONE" if small else "CELL")
        node.find(HP + "pos").attrib.update({"treatAsChar": str(int(small)),      # a small table keeps its place in the text and stays in one piece
                                              "horzAlign": "CENTER" if spec.get("middle") else "LEFT"})
        for name in ("outMargin", "inMargin"):
            node.find(HP + name).attrib.update({"left": str(MARGIN[0]) if name[0] == "i" else "0", "right": str(MARGIN[0]) if name[0] == "i" else "0",
                                                "top": str(MARGIN[1]) if name[0] == "i" else "0" if small else "141",
                                                "bottom": str(MARGIN[1]) if name[0] == "i" else "0" if small else "567"})
        for tr in node.findall(HP + "tr"):
            for tc in list(tr.findall(HP + "tc")):
                at = tc.find(HP + "cellAddr")
                i, j = int(at.get("rowAddr")), int(at.get("colAddr"))
                cell = cells.get((i, j))
                if cell is None:
                    tr.remove(tc)
                    continue
                tc.set("borderFillIDRef", self._border(cell["edges"], cell["fill"], cell["slash"]))
                tc.set("header", str(int(i < spec["header"])))
                tc.set("hasMargin", "0")
                tc.find(HP + "cellSpan").attrib.update({"colSpan": str(cell["columns"]), "rowSpan": str(cell["rows"])})
                tc.find(HP + "cellSz").attrib.update({"width": str(sum(widths[j:j + cell["columns"]])), "height": str(sum(heights[i:i + cell["rows"]]))})
                tc.find(HP + "cellMargin").attrib.update({"left": str(MARGIN[0]), "right": str(MARGIN[0]), "top": str(MARGIN[1]), "bottom": str(MARGIN[1])})
                frame = tc.find(HP + "subList")
                frame.set("vertAlign", "TOP" if cell["top"] else "CENTER")
                self._write(frame, block.rows[i][j], cell, char, styled_runs, block.cell_spans.get((i, j)) or ())
        table.mark_dirty()
        return table

    def _write(self, frame, text, cell, char, styled_runs, spans):
        from copy import deepcopy
        from .blocks import clip_ranges
        first = frame.find(HP + "p")
        for run in first.findall(HP + "run"):
            first.remove(run)
        for extra in first.findall(HP + "linesegarray"):
            first.remove(extra)
        at, lines = 0, text.split("\n")
        for k, line in enumerate(lines):
            p = first if not k else deepcopy(first)
            if k:
                for run in p.findall(HP + "run"):
                    p.remove(run)
                frame.append(p)
            align = cell["align"]
            if cell["slash"] and len(lines) == 2:        # the word above the diagonal, then the one below it
                align = ("RIGHT", "LEFT")[k] if cell["slash"] == "\\" else ("LEFT", "RIGHT")[k]
            p.set("paraPrIDRef", str(self._para(align)))
            p.set("styleIDRef", str(self.style))
            for value, kind, _notes in styled_runs(line, clip_ranges(spans, at, at + len(line))) if spans else [(line, None, ())]:
                run = p.makeelement(HP + "run", {"charPrIDRef": str(self._marked(kind, char))})
                t = run.makeelement(HP + "t", {})
                t.text = value
                run.append(t)
                p.append(run)
            at += len(line) + 1

    def _marked(self, kind, char):
        if not kind or kind == "body" or not getattr(self.look, "highlight", False):
            return char
        from .grades import GRADE_STYLE
        from .hwpx_writer import STYLE_ALIAS
        color = "#C00000" if kind == "pending" else GRADE_STYLE.get(STYLE_ALIAS.get(kind, kind), {}).get("color")
        return self.doc.oxml.ensure_run_style(base_char_pr_id=char, color=color) if color else char

    def _size(self, spec, width):
        """The printed size at the width the table gets, within what reads well."""
        return max(750, min(round(self.body * 100) - 100, round(spec["em"] * width / 10) * 10))

    @staticmethod
    def _need(text, width, height, line, slash):
        from .line_places import _width
        from math import ceil
        room = max(1, width - 2 * MARGIN[0]) / height
        count = sum(max(1, ceil(sum(map(_width, part)) * 1.02 / room)) for part in text.split("\n"))
        return count * line + 2 * MARGIN[1] + (line * .3 if slash else 0)


def _shares(parts, total):
    """Whole numbers in these proportions that add up to the total."""
    out, done, given = [], 0.0, 0
    for part in parts:
        done += part
        out.append(round(total * done / sum(parts)) - given)
        given += out[-1]
    return out
