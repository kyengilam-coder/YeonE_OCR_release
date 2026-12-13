from types import SimpleNamespace

from yeone_ocr.pdf_contents import contents_equivalent, contents_groups, contents_key


def _page(*rows):
    words = []
    for i, (left, right) in enumerate(rows):
        for x, value in ((34, left), (211, right)):
            if value:
                words.append((x, 62+17*i, x+155, 73+17*i, value))
    return SimpleNamespace(rect=SimpleNamespace(width=420), get_text=lambda kind: words)


def _paras(*texts):
    return tuple(SimpleNamespace(text=t) for t in texts)


def test_tab_alignment_uses_source_spelling_and_removes_printed_leaders():
    page = _page(("288.阿魏唐附…………(217)", "301.草拨今附，根附…(221)"),
                 ("289.卢会今附…………(217)", "302.革澄茄今附………(221)"))
    selected = _paras("288.阿魏唐附………(217) 301.畢撥今附, 根附…(221)",
                      "289. 盧會今附 …………((217) 302. 畢澄茄今·附\t(221)")
    groups = contents_groups(page, selected)
    assert groups == [
        ("차례 항목", "288. 阿魏 唐附\t(217)\t301. 畢撥 今附, 根附\t(221)"),
        ("차례 항목", "289. 盧會 今附\t(217)\t302. 畢澄茄今·附\t(221)"),
    ]
    assert contents_key("".join(p.text for p in selected)) == contents_key("".join(t for _,t in groups))


def test_restore_only_printed_folios_for_same_entry_if_enabled():
    page = _page(("291.胡黄连今附………(218)", "304.使君子今附………(221)"),
                 ("292.天麻今附…………(218)", "305.蜜蒙花今附………"))
    selected = _paras("291.·黃連今附……(28) 304.使君子今附",
                      "292. 天·今附………(219) 305.蜜··今附\t(22)")
    assert "(28)" in contents_groups(page, selected)[0][1]
    fixed = contents_groups(page, selected, restore_folios=True)
    assert fixed[0][1] == "291. ·黃連 今附\t(218)\t304. 使君子 今附\t(221)"
    assert fixed[1][1] == "292. 天· 今附\t(219)\t305. 蜜·· 今附\t(22)"
    assert contents_key("".join(p.text for p in selected), ignore_folios=True) == contents_key(
        "".join(t for _, t in fixed), ignore_folios=True)


def test_wrapped_notes_preserve_left_and_right_columns():
    page = _page(("297.茅香花今附，白茅香花", "310.干苔新补(223)"),
                 ("续注……(220)", "311.船底苔新补(223)"),
                 ("298.零陵香今附(220)", "1312.地笋新补(223)"))
    selected = _paras("297.茅香花今附, 白茅香花 310. 干苔新補\t(223)",
                      "續注……………(220) 311.船底苔新補\t(223)",
                      "298.零陵香今附…………(220) 312.地筍新補\t(223)",
                      "右草部中品之下合七十种十四种神農本經, ",
                      "十二种唐本先附, 二十四种今附.", "『嘉祐本草』草部下品之上卷第十")
    groups = contents_groups(page, selected)
    assert groups[0][1].endswith("\t\t310. 干苔 新補\t(223)")
    assert groups[1][1] == "續注\t(220)\t311. 船底苔 新補\t(223)"
    assert groups[3] == ("차례 요약", "右草部中品之下合七十种十四种神農本經, 十二种唐本先附, 二十四种今附.")
    assert groups[4] == ("차례 제목", "『嘉祐本草』草部下品之上卷第十")


def test_reject_unrelated_page_or_unpaginated_listing():
    page = _page(("1.玉泉本经(78)", "4.空青本经(80)"), ("2.玉屑别录(78)", "5.绿青别录(80)"))
    assert contents_groups(page, _paras("288.阿魏唐附(217) 301.畢撥今附(221)",
                                        "289.盧會今附(217) 302.畢澄茄今附(221)")) is None
    assert contents_groups(page, _paras("1.玉泉本經 4.空靑本經", "2.玉屑別錄 5.綠靑別錄")) is None


def test_single_column_ending_splits_merged_labels_and_folios():
    page = _page(("10.题甲", ""), ("11.题乙", ""), ("12.题丙", ""))
    selected = _paras("10.題甲(571)11.題乙", "……(573)", "12.題丙",
                      "……(573)", "[附一]書稿簡目 … (580)藥名索引(605)『本草』目錄終")
    groups = contents_groups(page, selected)
    assert groups[1] == ("차례 한 단", "11. 題乙\t(573)")
    assert groups[-2:] == [("차례 한 단", "藥名索引\t(605)"), ("차례 제목", "『本草』目錄終")]


def test_reverse_order_fragments_only_pair_whole_numbered_entries():
    page = _page(("135.天门冬本经(133)", "154.柴胡本经(148)"),
                 ("136.麦门冬本经(135)", "155.防葵本经(148)"),
                 ("137.术本经(135)", "156.著实本经(149)"),
                 ("138.女萎本经(136)", "157.庵子本经(149)"))
    selected = _paras("135.天門冬本經(133) 154.柴胡本經(148)",
                      "136.麥門冬本經(135) 155.防葵本經(148)",
                      "156.著實本經(149)", "137.术本經(135)",
                      "138.女萎本經(136) 157.庵子本經(149)")
    groups = contents_groups(page, selected)
    assert groups[2] == ("차례 항목", "137. 术 本經\t(135)\t156. 著實 本經\t(149)")
    before = "".join(p.text for p in selected)
    after = "".join(t for _, t in groups)
    assert contents_equivalent(before, after)
    assert not contents_equivalent(before, after.replace("术", "朮"), ignore_folios=True)
    assert not contents_equivalent(before, after.replace("156.", "154."), ignore_folios=True)
    assert not contents_equivalent(before, after.replace("(149)", "(148)"))


def test_isolated_right_entry_and_folio_following_a_complete_left_entry():
    from yeone_ocr.pdf_contents import contents_columns
    rows = ["138. 女萎 本經\t(136)\t157. 庵子 本經\t(149)",
            "139. 黃精 別錄\t(137)\t158. 薏苡仁經\t(149)",
            "159. 車前子 本經, 葉·根附", "140. 干地黃 本經\t(138)", "\t(150)",
            "141. 菖蒲 本經\t(139)\t160. 薪子 本經\t(151)"]
    left, right = contents_columns(rows)
    assert [line.split(".")[0] for line in left] == ["138","139","140","141"]
    assert [line.split(".")[0] for line in right] == ["157","158","159","160"]
    assert right[2] == "159. 車前子 本經, 葉·根附\t(150)"


def test_mixed_right_note_confirmed_by_geometry_stays_on_original_entry():
    from yeone_ocr.pdf_sheets import resolve
    page = _page(("244.款冬本经(201)", "266.水萍经(210)"),
                 ("245.牡丹本经(201)", "267.海藻本经，马藻、石帆、水"),
                 ("246.防己本经，木防己续注", "松续注……(210)"),
                 ("(202)", "268.昆布别录(211)"))
    source = _paras("244.款冬本經 (201) 266.水萍經(210)",
                    "245.牡丹本經(201) 267.海藻本經, 馬藻·石帆·水",
                    "246.防己本經, 木防已續注 松續注(210)", "(202) 268.昆布別錄(211)")
    groups = resolve("contents",page,source,False)
    assert groups[2][1] == "246. 防己 本經, 木防已續注\t(202)"
    assert groups[4][1] == "267. 海藻 本經, 馬藻·石帆·水松續注\t(210)"


def test_bottom_left_entry_wraps_to_top_right_before_next_number():
    from yeone_ocr.pdf_contents import contents_columns
    left, right = contents_columns([
        "224. 草 本經\t(189)\t木續注", "225. 菝葜 別錄\t(189)\t\t(190)",
        "226. 通草 本經, 燕覆子附, 通脫\t\t227. 瞿麥 本經\t(191)",
        "228. 敗醬 本經\t(191)\t229. 白芷 本經\t(191)",
    ])
    # The right-column number 228 is inconsistent with the explicitly
    # paired cells. In ambiguous blocks retain the fragments.
    assert left[-1].startswith("228.")
    assert right[0] == "木續注"
    left, right = contents_columns([
        "223. 狗脊 本經\t(188)\t木續注", "224. 草 本經\t(189)\t\t(190)",
        "225. 菝葜 別錄\t(189)\t227. 瞿麥 本經\t(191)",
        "226. 通草 本經, 燕覆子附, 通脫\t\t228. 敗醬 本經\t(191)",
    ])
    assert left[-1] == "226. 通草 本經, 燕覆子附, 通脫木續注\t(190)"
    assert right[0] == "227. 瞿麥 本經\t(191)"


def test_wrapped_folio_recovery_requires_two_consecutive_anchor_numbers():
    from yeone_ocr.pdf_sheets import resolve
    page = _page(("704.乌贼鱼骨本经(408)", "725.蛤蚧今附(417)"),
                 ("705.蟹本经，续", "726.鲮鲤甲别录(417)"),
                 ("注……(409)", "727.蜘蛛别录(417)"),
                 ("706.原蚕蛾别录(410)", "728.蜻蛉别录(418)"))
    selected = _paras("704.烏賊魚骨本經(408) 725.蛤蚧今附(417)",
                      "705.蟹本經, 續 726.鯪鯉甲別錄(417)", "注…… 727.蜘蛛別錄(417)",
                      "706.原蠶蛾別錄(410) 728.蜻蛉別錄(418)")
    assert resolve("contents",page,selected,False)[1][1].endswith("續注……")
    assert resolve("contents",page,selected,True)[1][1].endswith("續注\t(409)")
    mismatch = selected[:-1] + _paras("707.原蠶蛾別錄(410) 728.蜻蛉別錄(418)")
    assert "(409)" not in resolve("contents",page,mismatch,True)[1][1]


def test_opposite_folio_already_in_ocr_is_never_added_twice():
    from yeone_ocr.pdf_sheets import resolve
    page = _page(("53.甲本经(106)", "62.乙本经(109)"),
                 ("54.铁精本经，针", "63.太阴今附，盐精附"),
                 ("砂、锻下铁屑", "(109)"),
                 ("尖续注(106)", "64.密佗僧唐附(109)"),
                 ("55.铁粉今附(107)", "65.桃花石唐附(110)"))
    selected = _paras("53.甲本經(106) 62.乙本經(109)", "54.鐵精本經, 針 63.太陰今附, 鹽精附",
                      "砂·鍛下鐵屑(109)", "尖續注(106) 64.密佗僧唐附(109)",
                      "55.鐵粉今附(107) 65.桃花石唐附(110)")
    groups = resolve("contents",page,selected,True)
    assert len(groups) == 7
    assert groups[1][1] == "54. 鐵精 本經, 針砂·鍛下鐵屑尖續注\t(106)"
    assert groups[4][1] == "63. 太陰 今附, 鹽精附\t(109)"
