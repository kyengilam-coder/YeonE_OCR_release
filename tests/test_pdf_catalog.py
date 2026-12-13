from types import SimpleNamespace

from hwpx import HwpxDocument

from yeone_ocr.ai_document_edit import Document, HH, HP
from yeone_ocr.pdf_catalog import catalog_groups, catalog_names, install_tab
from yeone_ocr.pdf_reflow import style_for


def _rows(*texts):
    return [(25, 50+i*15, 300, 12, text) for i, text in enumerate(texts)]


def test_catalog_pairs_preserve_spelling_and_split_credit_and_summary():
    rows = _rows("校正医书官", "28.青芝本经31.石斛本经", "29.白芝本经32.甘草别录", "30.赤芝本经")
    selected = [SimpleNamespace(text="校正醫書官28.靑芝本經31.石斛本經29.白芝"),
                SimpleNamespace(text="本經32.甘草別錄30.赤芝本經右草部合五种")]
    groups = catalog_groups(rows, selected)
    assert groups == [("편자", "校正醫書官"),
                      ("목록", "28. 靑芝 本經\t31. 石斛 本經"),
                      ("목록", "29. 白芝 本經\t32. 甘草 別錄"),
                      ("목록", "30. 赤芝 本經"),
                      ("목록 요약", "右草部合五种")]
    text = groups[2][1]
    assert [text[a:b] for a,b in catalog_names(text)] == ["白芝", "甘草"]
    assert catalog_groups(rows, [SimpleNamespace(text="\n".join(t for _, t in groups))]) == groups


def test_catalog_does_not_infer_pairs_from_inline_references_or_wrong_page():
    rows = _rows("1.正文3.正文", "2.正文4.正文")
    assert catalog_groups(rows, [SimpleNamespace(text="1.正文3.正文2.正文4.正文")]) is None
    selected = [SimpleNamespace(text="5.甲本經7.乙本經6.丙本經8.丁本經")]
    assert catalog_groups(rows, selected) is None
    assert catalog_groups(_rows("5.甲本經", "7.乙本經", "6.丙本經", "8.丁本經"), selected) is None


def test_catalog_style_uses_reusable_hancom_tab_stop(tmp_path):
    source = tmp_path / "source.hwpx"
    with HwpxDocument.new() as f:
        f.add_paragraph("甲乙")
        f.save_to_path(source)
    doc = Document(source)
    name = style_for(doc, "목록", 1100, 150)
    install_tab(doc, name)
    tabs = doc.header.find(".//" + HH + "tabProperties")
    count = len(tabs)
    install_tab(doc, name)
    assert len(tabs) == count == int(tabs.get("itemCnt"))
    prop = doc.properties[doc.styles[name].get("paraPrIDRef")]
    tab = next(t for t in tabs if t.get("id") == prop.get("tabPrIDRef"))
    current, fallback = tab.iter(HH + "tabItem")
    assert current.get("type") == fallback.get("type") == "LEFT"
    assert int(current.get("pos")) * 2 == int(fallback.get("pos"))
    assert current.get("unit") == "HWPUNIT"
    assert prop.find(HH + "align").get("horizontal") == "LEFT"
    assert tab.find(HP + "switch") is not None


def test_catalog_continuation_stays_in_right_column():
    rows = _rows("1.甲本经4.丁本经，附", "2.乙本经注释", "3.丙本经5.戊本经")
    raw = "1.甲本經4.丁本經, 附2.乙本經注釋3.丙本經5.戊本經"
    selected = [SimpleNamespace(text=raw)]
    words = [(x, 12*i, x+40, 12*i+10, t) for i, pair in enumerate(
        [("1.甲本经", "4.丁本经，附"), ("2.乙本经", "注释"), ("3.丙本经", "5.戊本经")])
        for x, t in zip((10,110), pair)]
    page = SimpleNamespace(rect=SimpleNamespace(width=200), get_text=lambda _: words)
    assert catalog_groups(rows, selected) is None
    result = catalog_groups(rows, selected, page=page)
    assert result[1] == ("목록", "2. 乙 本經\t注釋")
    assert "".join("".join(t.split()) for _,t in result) == "".join(raw.split())
    words[2] = (10,12,50,22,"9.乙本经")
    assert catalog_groups(rows, selected, page=page) is None
