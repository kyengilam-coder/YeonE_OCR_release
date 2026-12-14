"""Offline checks for unnumbered plate pages, citations and appendix boundaries."""
from types import SimpleNamespace

import pymupdf

from _hwpx_fixtures import rec, text_region
from yeone_ocr.blocks import Block
from yeone_ocr.publication_art import cover_blocks
from yeone_ocr.publication_references import bibliography
from yeone_ocr.publication_sections import _labels
from yeone_ocr.publication import _join


def match(lines, result):
    record = rec(1,[text_region(str(i),[s]) for i,s in enumerate(lines)])
    return bibliography(record,[SimpleNamespace(text=s) for s in result])


def test_combined_titles_and_books_split_only_with_separate_source_evidence():
    data = ["[附一]著作簡目","一、輯複本","1.《一》輯複本","2.《二》輯複本","二、校點本","3.《三》校點本"]
    output = ["[附一]著作簡目一·輯複本","1.『一』輯複本","2.『二』輯複本二·校點本","3.『三』校點本"]
    assert match(data,output)==[
        ("부록 제목","[附一]著作簡目"),("부록 소제목","一·輯複本"),("참고문헌","1. 『一』輯複本"),
        ("참고문헌","2. 『二』輯複本"),("부록 소제목","二·校點本"),("참고문헌","3. 『三』校點本")]
    assert match(data,output[:-1]) is None
    assert match(data,output+["가\t나"]) is None


def test_do_not_collapse_numbered_items_across_page():
    def row(role,text):
        return {"_role":role,"pieces":[{"text":text}],"page_break":"flow"}
    last = row("계속","22. 『문헌』")
    plans = [(8,{"edits":[{"rows":[last],"end":20}]})]
    selected = [SimpleNamespace(id=21)]
    assert not _join(plans,9,selected,[row("계속","23. 『다음』"),row("본문","본문")])
    last["_role"]="참고문헌"
    last["pieces"][0]["text"]="22. 『문헌』. 2023;"
    rows = [row("계속","3(1):10~12"),row("참고문헌","23. 다음")]
    assert _join(plans,9,selected,rows)
    assert last["pieces"][0]["text"].endswith("; 3(1):10~12")
    assert len(rows)==1


def test_citations_preserve_wrapped_folios_and_distinct_labels():
    lines = ["148.作者. 1987;", "12(3):56~57","149.著者. 1988; 5:12", "150.著者. 1989; 6:13"]
    # A page range and the next serial run together are ambiguous.
    assert match(lines,["".join(lines)]) is None
    assert match(lines,[lines[0]+lines[1],*lines[2:]])==[
        ("참고문헌","148. 作者. 1987;12(3):56~57"),("참고문헌","149. 著者. 1988; 5:12"),
        ("참고문헌","150. 著者. 1989; 6:13")]
    assert _labels([("본문","[附三]圖"),("장제목","說明"),("장제목","圖12海鹽")])==[
        ("부록 제목","[附三]圖"),("부록 소제목","說明"),("그림 설명","圖12海鹽")]


def test_new_volume_can_have_a_picture_below_a_generated_heading():
    from yeone_ocr.publication_sections import _volume_art
    record = rec(1,[text_region("a",["图2海盐"],box=(.4,.51,.6,.54))])
    rows = [SimpleNamespace(text="草卷之二",editable=False), SimpleNamespace(text="圖2海鹽",editable=True)]
    assert _volume_art(rows,record)==[("권제목","草卷之二"),("그림 설명","圖2海鹽")]
    rows[0].text = "도표"
    assert _volume_art(rows,record) is None


def test_number_only_scan_kept_when_plates_are_neighbours(tmp_path):
    path=tmp_path/"test.pdf"
    with pymupdf.open() as pdf:
        for n in range(1,21):
            page=pdf.new_page(width=400,height=560)
            if n in (9,10,15):
                page.draw_rect((45,66,355,490),width=2)
                for i in range(1,19):
                    page.draw_circle((210,270),i*7,width=1)
        pdf.save(path)
    originals=[rec(n,[]) for n in range(8,17)]
    blocks=[Block("para",page=n,text="내용") for n in (8,9,11,15,16)]
    args=SimpleNamespace(pdf=path,hwpx_publication=True,display="simple")
    out, kept=cover_blocks(blocks,args,originals,tmp_path)
    assert [(b.page,b.type) for b in out]==[
        (8,"para"),(9,"image"),(10,"image"),(11,"para"),(15,"para"),(16,"para")]
    assert kept=={9:"내용",10:""}
    assert out[3].layout["page_break_before"]
