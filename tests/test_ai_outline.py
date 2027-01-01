"""Bookmarks of a book with studies, an appendix, a list of works and an index behind its volumes (names are made up)."""
import json
from types import SimpleNamespace

import pytest

from yeone_ocr import ai_outline as A
from yeone_ocr import pdf_outline as O


def reading(page, lines):
    return {"pdf_page": page, "merged": {"regions": [{"kind": "본문", "paragraphs": [{"columns": [{"text": t} for t in lines]}]}]}}


BODY = ["此書所載諸藥皆依舊本次第而錄其文字異同別為校記附於各條之後", "凡引用諸家之說悉標明出處以便讀者覆核原書不致混淆其間異同"]
NAMES = [f"{k}.甲草 {k + 1}.乙石 {k + 2}.丙木 {k + 3}.丁皮" for k in range(173, 197, 4)]
WORKS = [f"{k}.某甲.論舊本草之{k}.某地醫學,1960;3({k}):{k}~{k + 2}" for k in range(1, 9)]


def book():
    """({page: [[level, title]]} as an edit gave them, records) of 60 pages; a list of names, one of works and an index were called a contents."""
    pages = {n: BODY for n in range(1, 61)}
    pages[3] = ["目录", "《某本草》玉部卷第一……（1）", "《某本草》草部卷第二……（9）", "《某本草》研究资料……（30）", "药名索引……（50）"]
    pages[10], pages[18] = ["《某本草》玉部卷第一", *BODY], ["《某本草》草部卷第二", *BODY]
    pages[40] = ["《某本草》研究资料", "1. 編者傳略", *BODY]
    pages[43] = ["5.《某本草》引的圖", *NAMES]
    pages[44] = NAMES
    pages[46], pages[47] = ["6.《某本草》新分条", *BODY], ["1. 新分条有多少", *BODY]
    pages[50] = ["[附一]某甲文章简目", *WORKS]
    pages[51] = WORKS
    pages[54] = ["药名索引", "二画", "丁皮…… 320", "三画", "大草…… 410"]
    pages[55] = ["四画", "木甲…… 32", "木乙…… 33", "木丙…… 39", "五画", "石甲…… 41", "石乙…… 47"]
    heads = {3: [[3, "目录"]], 10: [[2, "《某本草》玉部卷第一"]], 18: [[2, "《某本草》草部卷第二"]], 40: [[3, "《某本草》研究资料"], [5, "1. 編者傳略"]],
             43: [[3, "차례"], [5, "5.《某本草》引的圖"]], 44: [[3, "차례"]], 46: [[5, "6.《某本草》新分条"]], 47: [[5, "1. 新分条有多少"], [6, "[注]"]],
             50: [[3, "[附一]某甲文章简目"]], 51: [[3, "차례"]], 54: [[3, "药名索引"]], 55: [[3, "차례"]]}
    return heads, [reading(n, t) for n, t in pages.items()]


def test_lists_of_names_works_and_an_index_are_no_contents():
    heads, records = book()
    rows = O.rows_of(heads, 60, records)
    assert [(r[1], r[2]) for r in rows if r[3] == O.LIST] == [("목차", 3), ("药名索引", 54)]
    assert ["5.《某本草》引的圖", 43] in [r[1:3] for r in rows]                 # the heading of a page that was called a contents
    assert [r[1] for r in rows if r[2] >= 54] == ["药名索引", "二画", "三画", "四画", "五画"]


def test_a_heading_the_contents_lists_between_two_others_is_found_on_its_page():
    heads, records = book()
    records[2] = reading(3, ["目录", "《某本草》玉部卷第一……（1）", "《某本草》草部卷第二……（9）", "4.《某本草》引的蜀本……（35）", "5.《某本草》藥物出處分析……（38）", "6.《某本草》新分条……（41）"])
    records[40] = reading(41, ["4.《某本草》引的蜀本", *BODY])
    records[43] = reading(44, [*NAMES, "5.《某本草》新增藥出處分析", *BODY])
    heads = {**heads, 41: [[5, "4.《某本草》引的蜀本"]], 43: [[3, "차례"]], 44: [[3, "차례"]]}
    rows = [r[:3] for r in O.rows_of(heads, 60, records) if O._running(r[1])]
    assert [r[1:] for r in rows if r[2] > 40][:3] == [["4.《某本草》引的蜀本", 41], ["5.《某本草》新增藥出處分析", 44], ["6.《某本草》新分条", 46]]
    assert len({r[0] for r in rows if 40 < r[2] < 47}) == 1


def test_a_drug_of_the_same_number_does_not_hide_it():
    found = {41: [[5, "4.《某本草》引的蜀本"]], 46: [[5, "6.《某本草》新分条"]]}
    told = [("4.《某本草》引的蜀本", 35), ("5.《某本草》藥物出處分析", 38), ("6.《某本草》新分条", 41)]
    pages = {n: reading(n, BODY) for n in range(41, 47)}
    pages[44] = reading(44, [BODY[0], "5.《某本草》新增藥出處分析", BODY[1]])
    O._sisters(found, told, pages, {7: [(5, "5. 綠青")]})
    assert found[44] == [[5, "5.《某本草》新增藥出處分析"]]
    O._sisters(found, told, pages, {})
    assert len(found[44]) == 1


def test_the_headings_of_a_page_called_a_contents_are_kept():
    regions = [{"id": f"page-group-{k}", "kind": "본문", "paragraphs": [{"columns": [{"text": t}]}]} for k, t in enumerate(("5. 引的圖", "甲草"))]
    record = {"pdf_page": 1, "merged": {"regions": regions}, "_page_structure": {"kind": "차례", "groups": [["소제목"], ["차례 한 단"]]}}
    assert O.headings(record) == [[3, "차례"], [5, "5. 引的圖"]]


def flat(heads, records):
    ranked = O.ranked(heads, 60, records)
    return list(ranked), O.left_out(heads, ranked, ranked.contents)


def test_the_levels_of_an_ai_make_the_tree_and_no_letter_changes():
    heads, records = book()
    rows, spare = flat(heads, records)
    assert "[注]" in [r[2] for r in spare] or not spare
    want = {"1. 編者傳略": 2, "5.《某本草》引的圖": 2, "6.《某本草》新分条": 2, "1. 新分条有多少": 3}
    seen = []

    def organize(entries, contents):
        seen.extend(contents)
        return [0 if not d else want.get(t, d) for d, _k, t, _p in entries]
    out = O.nested(O.arranged(rows, spare, organize, ["《某本草》研究资料"], heads))
    assert seen == ["《某本草》研究资料"]
    depth = {r[1]: r[0] for r in out}
    assert depth["6.《某本草》新分条"] == 2 and depth["1. 新分条有多少"] == 3 and depth["5.《某本草》引的圖"] == 2
    assert [r[1:3] for r in out] == [[r[2], r[3]] for r in rows]
    assert depth["四画"] == 2 and depth["药名索引"] == 1


def test_a_name_that_stands_twice_on_a_page_keeps_both_places():
    heads = {1: [[3, "甲書"], [4, "一、已出"], [6, "C.其他書"], [5, "三、已佚"], [6, "A.輯佚書"], [6, "C.其他書"]], 2: [[3, "乙書"]]}
    rows = [(3, O.CHAPTER, "甲書", 1), (5, O.GROUP, "一、已出", 1), (6, O.ITEM, "三、已佚", 1), (3, O.CHAPTER, "乙書", 2)]
    got = []
    O.arranged(rows, O.left_out(heads, rows), lambda entries, _c: got.extend(e[2] for e in entries), (), heads)
    assert got == ["甲書", "一、已出", "C.其他書", "三、已佚", "A.輯佚書", "C.其他書", "乙書"]


def test_no_answer_leaves_the_rows_as_they_are():
    heads, records = book()
    rows, spare = flat(heads, records)
    assert O.arranged(rows, spare, lambda *_: None) == rows
    assert O.arranged(rows, spare, None) == rows


class Client:
    def __init__(self, answer):
        self.answer, self.prompts = answer, []

    def request(self, **kw):
        self.prompts.append(kw["prompt"])
        assert kw["images"] == []
        return json.dumps({"marks": self.answer(kw["prompt"])}), True


def lines(prompt):
    return [row.split(" ", 2)[:2] for row in prompt.split("Lines:\n")[-1].splitlines() if row != "…" and " = " not in row]


ENTRIES = [(1, O.LIST, "목차", 2), (1, O.VOLUME, "卷第一 玉部", 5), *((2, O.ITEM, f"{k}. 甲{k}", 5 + k) for k in range(1, 31)),
           (1, O.VOLUME, "卷第二 草部", 40), (1, O.CHAPTER, "研究", 50), (0, O.ITEM, "1. 傳略", 50), (1, O.ITEM, "2. 概況", 51)]


def test_long_rows_of_entries_are_sent_in_short_and_take_one_level(tmp_path):
    client = Client(lambda p: "\n".join(f"{k} {3 if d == '2' else 2 if k in ('35', '36') else 1}" for k, d in lines(p)))
    found, sent = A.levels(ENTRIES, client, "m", contents=["卷第一 玉部"], cache=tmp_path)
    assert sent == 1 and "甲15" not in client.prompts[0] and "卷第一 玉部" in client.prompts[0]
    assert found[0] == 1 and set(found[2:32]) == {3} and found[-2:] == [2, 2]
    assert A.levels(ENTRIES, client, "m", contents=["卷第一 玉部"], cache=tmp_path) == (found, 0)


def test_volumes_stay_and_an_answer_that_drops_the_book_is_refused():
    drop = Client(lambda p: "\n".join(f"{k} {0 if k == '33' else d}" for k, d in lines(p)))
    assert A.levels(ENTRIES, drop, "m")[0][32] == 1
    for answer in (lambda p: "\n".join(f"{k} 0" for k, _d in lines(p)), lambda p: "2 1", lambda p: "nothing"):
        with pytest.raises(ValueError):
            A.levels(ENTRIES, Client(answer), "m")


def test_a_long_list_goes_in_parts_that_know_the_ones_before(monkeypatch):
    monkeypatch.setattr(A, "LINES", 3)
    client = Client(lambda p: "\n".join(f"{k} {d}" for k, d in lines(p)))
    found, sent = A.levels(ENTRIES, client, "m")
    assert sent == len(client.prompts) > 1 and "The lines before" in client.prompts[1]
    assert found == [e[0] for e in ENTRIES]


def test_the_pdf_alone_gets_them_too_and_keeps_the_documents_own(tmp_path):
    import pymupdf
    heads, records = book()
    (tmp_path / O.NAME).write_text(json.dumps({"version": O.VERSION, "pages": {str(r["pdf_page"]): {"text": O.fingerprints([r])[r["pdf_page"]], "heads": heads.get(r["pdf_page"], [])}
                                                                               for r in records}, "document": {}}), encoding="utf-8")
    doc = pymupdf.open()
    for _ in range(60):
        doc.new_page()
    calls = []

    def organize(entries, _contents):
        calls.append(1)
        return [2 if t.startswith(("5.", "6.")) else d for d, _k, t, _p in entries]
    rows, source = O.make(records, doc, tmp_path, lambda _n: None, organize=organize)
    assert source == "제목" and calls == [1]
    assert next(r for r in rows if r[1].startswith("6."))[0] == 2
    O.keep_document(tmp_path, O.fingerprints(records), rows, O.line_marks(records), ai=True)
    again, _source = O.make(records, doc, tmp_path, lambda _n: None, organize=organize)
    assert calls == [1] and again == rows


def test_the_document_gets_the_same_levels():
    from lxml import etree
    from yeone_ocr import hwpx_outline as H
    texts = [("권제목", "《某本草》玉部卷第一"), ("장제목", "研究資料"), ("소제목", "6. 新分條"), ("소제목", "1. 有多少"), ("작은 제목", "（一）甲"), ("본문", BODY[0])]
    nodes = []
    for _role, text in texts:
        node = etree.Element(H.HP + "p"); run = etree.SubElement(node, H.HP + "run", charPrIDRef="0"); etree.SubElement(run, H.HP + "t").text = text
        nodes.append(node)
    role = {id(n): r for n, (r, _t) in zip(nodes, texts)}
    page = {id(n): k + 1 for k, n in enumerate(nodes)}
    want = {"6. 新分條": 2, "1. 有多少": 3, "（一）甲": 4}
    kept = []
    H.arrange(nodes, lambda n: role[id(n)], False, lambda n: page[id(n)], (), kept, lambda entries, _c: [want.get(t, 1) for _d, _k, t, _p in entries])
    assert [(r[0], r[1]) for r in kept] == [(1, "《某本草》玉部卷第一"), (1, "研究資料"), (2, "6. 新分條"), (3, "1. 有多少"), (4, "（一）甲")]
    assert nodes[3].find(f".//{H.HP}bookmark").get("name") == H.label(3, "1. 有多少", O.ITEM)


def test_a_pdf_made_alone_asks_for_it_only_where_ai_is_on(monkeypatch):
    from yeone_ocr import gui_hwpx_layout as G
    monkeypatch.setattr(G, "editor_choice", lambda app: "claude")
    assert G.outline_options(SimpleNamespace()) == ["--hwpx-editor-ai", "claude"] and G.outline_options(SimpleNamespace(), False) == []
    monkeypatch.setattr(G, "editor_choice", lambda app: "off")
    assert G.outline_options(SimpleNamespace()) == []
