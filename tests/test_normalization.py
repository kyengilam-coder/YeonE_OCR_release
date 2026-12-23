"""0.7.1 문맥 정자·부호 정리: 원문 보존, 제한된 모델 선택, 실제 HWPX 출력."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from yeone_ocr.blocks import Block
from yeone_ocr.normalization import extract_msr_rules, normalize_blocks, normalize_text, rule_data
from yeone_ocr.normalization import NormalizationOptions, default_punctuation_rules, load_punctuation_rules, validate_punctuation_rules


def keep_valid(items):
    return {item["id"]: item["source"] for item in items if item["source"] in item["candidates"]}


class Offsets(unittest.TestCase):
    def test_anchors_cstyles_memos_follow_length_changing_rules(self):
        """부호 규칙이 글 길이를 바꿔도(，→, ) 책갈피·쓰임 범위·등급 범위·메모가 같은 글자를 가리킨다(내용별 문서의 쪽 책갈피·본경 범위)."""
        b = Block(type="para", text="汉书，云曰。髒腑", kind="본문", anchors=[(3, "PDF 2쪽"), (6, "PDF 3쪽")],
                  cstyles=[(3, 5, "bold"), (6, 8, "source")], spans=[(0, 2, "green")], memos=[(6, "m")])
        out, _ = normalize_blocks([b], resolver=lambda items: {})
        o = out[0]
        self.assertEqual(o.text, "漢書, 云曰. 臟腑")
        self.assertEqual((o.anchors, o.cstyles, o.spans, o.memos),
                         ([(4, "PDF 2쪽"), (8, "PDF 3쪽")], [(4, 6, "bold"), (8, 10, "source")],
                          [(0, 2, "green"),(4,5,"pending")], [(8, "m")]))
        self.assertEqual((o.text[o.anchors[0][0]], o.text[4:6], o.text[8:10]), ("云", "云曰", "臟腑"))
        self.assertEqual((b.text, b.anchors), ("汉书，云曰。髒腑", [(3, "PDF 2쪽"), (6, "PDF 3쪽")]))                  # 원본 블록은 그대로


class MsrData(unittest.TestCase):
    def test_full_ordered_macro_data_and_flags(self):
        data = rule_data()
        self.assertEqual(data["parameter_blocks"], 101)
        self.assertEqual(len(data["rules"]), 103)
        self.assertEqual(data["script_offset"], 196)
        self.assertEqual(data["sha256"], "ef5a067482dc042835763e9019e2dd8d121be1a0e1d112834b6418dfd2ba0ca1")
        rules = data["rules"]
        self.assertEqual([(r["find"], r["replace"]) for r in rules[:3]], [("，", ", "), ("、", "·"), ("。", ". ")])
        self.assertEqual(rules[-1]["find"], "餅")
        self.assertEqual([(a["id"], b["id"]) for a, b in zip(rules, rules[1:]) if a["source_block"] == b["source_block"]],
                         [(93, 94), (95, 96)])
        self.assertEqual((data["flags"]["MatchCase"], data["flags"]["FindRegExp"], data["flags"]["FindStyle"]), (0, 0, ""))

    def _fixture(self, **overrides):
        flags = dict(rule_data()["flags"], FindString="。", ReplaceString=". ", **overrides)
        statements = []
        for key, value in flags.items():
            literal = value if key == "Direction" else json.dumps(value, ensure_ascii=False)
            statements.append(f"{key} = {literal};")
        script = ('function Test() { HAction.GetDefault("AllReplace", HParameterSet.HFindReplace.HSet);'
                  'with (HParameterSet.HFindReplace) {' + "".join(statements) + '}'
                  'HAction.Execute("AllReplace", HParameterSet.HFindReplace.HSet);'
                  'HAction.Execute("AllReplace", HParameterSet.HFindReplace.HSet); }\x00')
        return script

    def test_extracts_data_never_executes_and_preserves_repeat(self):
        data = extract_msr_rules(b"binary header" + self._fixture().encode("utf-16le"), "fixture.msr")
        self.assertEqual([r["source_block"] for r in data["rules"]], [1, 1])
        with self.assertRaises(ValueError):
            extract_msr_rules(self._fixture(FindRegExp=1).encode("utf-16le"), "regex.msr")
        unsafe = self._fixture().replace("function Test() {", 'function Test() { malicious();')
        with self.assertRaises(ValueError):
            extract_msr_rules(unsafe.encode("utf-16le"), "not-executed.msr")
        with self.assertRaises(ValueError):
            extract_msr_rules(self._fixture(FindStyle="특정 서식").encode("utf-16le"), "styled.msr")


class ContextNormalization(unittest.TestCase):
    def test_clear_traditional_punctuation_and_yun_context(self):
        def resolve(items):
            return {item["id"]: choice for item, choice in zip(items, ["云", "雲", "雲", "云", "云"])}
        result = normalize_text("简体书，孔子雲：白云在天。浮云、雲云。", resolver=resolve)
        self.assertEqual(result.text, "簡體書, 孔子云 : 白雲在天. 浮雲·云云. ")
        self.assertFalse(result.review)
        self.assertTrue(any(c["stage"] == "model_context" for c in result.changes))

    def test_yun_cloud_phrase_across_attribution_boundary_needs_model(self):
        source = "陶雲中暑宜清熱。"
        out, pending = normalize_blocks([Block(type="para", text=source)])
        self.assertIn("陶雲中暑", out[0].text)
        self.assertFalse(pending["complete"])
        seen = []
        def resolve(items):
            seen.extend(items)
            return {i["id"]: "云" if i["source"] == "雲" else i["source"] for i in items}
        out, report = normalize_blocks([Block(type="para", text=source)], resolver=resolve)
        self.assertIn("陶云中暑", out[0].text)
        self.assertEqual(seen[0]["original_context"], source)
        self.assertTrue(report["complete"])

    def test_macro_hanzi_is_a_proposal_not_a_global_replacement(self):
        result = normalize_text("技術，白術；樹幹，干燥；贏得，羸弱；學校教育。", resolver=keep_valid)
        self.assertEqual(result.text, "技術, 白朮; 樹幹, 乾燥; 贏得, 羸弱; 學校敎育. ")
        self.assertNotIn("樹乾", result.text)
        self.assertNotIn("羸得", result.text)

    def test_model_can_choose_different_characters_at_each_occurrence(self):
        requests = []
        def decide(items):
            requests.extend(items)
            decisions = keep_valid(items)
            for item in items:
                before = item["context"][:item["target_offset"]]
                if item["source"] == "術" and before.endswith("何"):
                    decisions[item["id"]] = "朮"
                elif item["source"] == "干" and before.endswith("樹"):
                    decisions[item["id"]] = "幹"
                elif item["source"] == "干" and item["context"][item["target_offset"] + 1:].startswith("燥"):
                    decisions[item["id"]] = "乾"
            return decisions
        out, report = normalize_blocks([Block(type="para", text="技術，何術；樹干，干燥。", page=12)], resolver=decide)
        self.assertEqual(out[0].text, "技術, 何朮; 樹幹, 乾燥. ")
        self.assertTrue(report["complete"])
        self.assertTrue(all(r["original_context"] == "技術，何術；樹干，干燥。" for r in requests))
        self.assertTrue(all(d["page"] == 12 and d["block"] == 0 for d in report["decisions"]))

    def test_simplified_only_source_is_never_accepted_as_completed(self):
        requests = []
        def keep_wrong(items):
            requests.extend(items)
            return {item["id"]: item["source"] for item in items}
        out, report = normalize_blocks([Block(type="para", text="何术发言。")], resolver=keep_wrong)
        self.assertEqual(out[0].text, "何术发言. ")
        for item in requests:
            self.assertFalse(item["source_is_valid_traditional"])
            self.assertNotIn(item["source"], item["candidates"])
        self.assertFalse(report["complete"])
        self.assertEqual(report["summary"]["context_unresolved"], 2)

    def test_valid_traditional_original_still_gets_context_choice(self):
        requests = []
        def choose(items):
            requests.extend(items)
            return keep_valid(items)
        out, report = normalize_blocks([Block(type="para", text="皇后台了。")], resolver=choose)
        self.assertTrue(any(item["source"] == "后" for item in requests))
        self.assertTrue(any(item["source"] == "了" for item in requests))
        self.assertTrue(report["complete"])
        self.assertEqual(out[0].text, "皇后台了. ")

    def test_missing_invalid_or_invented_choices_preserve_source(self):
        for reply in ({}, {"1": "任意插入"}, {"999": "朮"}, {"1": None}):
            with self.subTest(reply=reply):
                out, report = normalize_blocks([Block(type="para", text="何術")], resolver=lambda _: reply)
                self.assertEqual(out[0].text, "何術")
                self.assertFalse(report["complete"])
                self.assertEqual(report["summary"]["context_unresolved"], 1)

    def test_unresolved_yun_and_names_are_not_globally_changed(self):
        out, report = normalize_blocks([Block(type="para", text="張雲，揚子雲，雲氣，詩雲。")])
        self.assertEqual(out[0].text, "張雲, 揚子雲, 雲氣, 詩雲. ")
        self.assertEqual(report["summary"]["yun_ambiguous"], 4)
        self.assertFalse(report["complete"])
        out2, rep2 = normalize_blocks([Block(type="para", text="其雲於後。")],
                                     resolver=lambda xs: {x["id"]: "云" for x in xs if x["source"] == "雲"})
        self.assertEqual(out2[0].text, "其云於後. ")
        self.assertTrue(rep2["complete"])

    def test_english_and_korean_word_guards(self):
        requests = []
        def all_macro_changes(items):
            requests.extend(items)
            return {item["id"]: item["candidates"][-1] for item in items}
        out, report = normalize_blocks([Block(type="para", text="OCR logo하고 榮고 O o。")], resolver=all_macro_changes)
        self.assertEqual(out[0].text, "OCR logo하고 榮衛 . .. ")
        self.assertEqual(report["summary"]["guarded_rules"], 4)
        self.assertTrue(report["complete"])
        self.assertEqual([i["source"] for i in requests], ["榮고", "O", "o"])

    def test_originals_metadata_markers_and_checklists_never_mutated(self):
        blocks = [Block(type="meta", text="OCR고.pdf"),
                  Block(type="para", text="简体，〔疑: 云〕〔干/乾〕〔→PDF 3쪽〕。〔疑: 术"),
                  Block(type="note", text="〔고지: 简体〕"), Block(type="uncertain", items=["术，云"]),
                  Block(type="report", text="原文: 云。")]
        original = deepcopy(blocks)
        out, _ = normalize_blocks(blocks, resolver=keep_valid)
        self.assertEqual(blocks, original)
        self.assertEqual(out[1].text, "簡體, 〔疑: 云〕〔干/乾〕〔→PDF 3쪽〕. 〔疑: 术")
        for index in (0, 2, 3, 4):
            self.assertEqual(out[index], blocks[index])

    def test_offsets_and_memos_follow_inserted_spaces(self):
        block = Block(type="para", text="甲，白術。乙", spans=[(3, 4, "green"), (5, 6, "blue")],
                      memos=[(3, "원문 術"), (5, "乙 메모")])
        out, _ = normalize_blocks([block], resolver=lambda xs: {x["id"]: "朮" for x in xs})
        self.assertEqual(out[0].text, "甲, 白朮. 乙")
        self.assertEqual(out[0].spans, [(4, 5, "green"), (7, 8, "blue")])
        self.assertEqual(out[0].memos, [(4, "원문 術"), (7, "乙 메모")])
        self.assertEqual(block.memos[0][0], 3)

    def test_tables_are_independent_and_source_rebuild_does_not_add_spaces_twice(self):
        source = [Block(type="table", rows=[["简体；", "何術"], ["云雨", "詩雲"]], page=4)]
        def resolve(items):
            return {i["id"]: {"云雨": "雲", "詩雲": "云"}.get(i["original_context"], i["source"]) for i in items}
        first, report = normalize_blocks(source, resolver=resolve)
        second, _ = normalize_blocks(source, resolver=resolve)
        self.assertEqual(first, second)
        self.assertEqual(first[0].rows, [["簡體; ", "何術"], ["雲雨", "詩云"]])
        self.assertTrue(any(d.get("row") == 0 and d.get("column") == 1 for d in report["decisions"]))
        self.assertEqual(source[0].rows[0][0], "简体；")

    def test_resolver_failure_is_audited_without_secret_and_cancel_propagates(self):
        def fail(_):
            raise RuntimeError("api_key=DO-NOT-LEAK")
        out, report = normalize_blocks([Block(type="para", text="何術")], resolver=fail)
        self.assertEqual(out[0].text, "何術")
        self.assertFalse(report["complete"])
        self.assertEqual(report["resolver_errors"][0]["type"], "RuntimeError")
        self.assertNotIn("DO-NOT-LEAK", json.dumps(report))
        def cancel(_):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            normalize_blocks([Block(type="para", text="何術")], resolver=cancel)

    def test_many_candidates_are_bounded_and_ids_unique(self):
        batches = []
        def decide(items):
            batches.append(items)
            return keep_valid(items)
        _, report = normalize_blocks([Block(type="para", text="術" * 65)], resolver=decide)
        self.assertEqual([len(b) for b in batches], [32, 32, 1])
        self.assertEqual(len({i["id"] for b in batches for i in b}), 65)
        self.assertTrue(report["complete"])

    def test_a_book_printed_in_traditional_keeps_its_characters(self):
        body = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往秋收冬藏" * 6     # 146 characters, 7 of them convertible
        text = body + "山峰 直冲 三个 厚朴 郁李 皇后 咸寒"
        blocks, report = normalize_blocks([Block(type="para", text=text), Block(type="para", text="医書")])
        self.assertEqual(blocks[0].text, text)
        self.assertEqual(blocks[1].text, "醫書")                       # exists in Simplified only: still converted
        self.assertTrue(report["options"]["printed_traditional"])
        # A Simplified book is converted as before, and a few characters say nothing about a document.
        simplified = "医药学论选国编书说话语门问题东西车马龙风云时间头长"
        blocks, report = normalize_blocks([Block(type="para", text=simplified + "山峰")])
        self.assertNotIn("printed_traditional", report["options"])
        self.assertIn("學論選國編書說話語", blocks[0].text)
        self.assertNotIn("printed_traditional", normalize_blocks([Block(type="para", text="皇后")])[1]["options"])

    def test_missing_opencc_is_explicit(self):
        with patch("yeone_ocr.collate.zh._cc", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "OpenCC"):
                normalize_blocks([Block(type="para", text="简体")])


class SelectableCorrections(unittest.TestCase):
    def test_three_switches_are_independent_in_all_combinations(self):
        from itertools import product
        for traditional, yun, punctuation in product((False, True), repeat=3):
            with self.subTest(traditional=traditional, yun=yun, punctuation=punctuation):
                asked = []
                def choose(items):
                    asked.extend(items)
                    return {x["id"]: "雲" for x in items}
                options = NormalizationOptions(traditional=traditional, yun=yun, punctuation=punctuation)
                source = Block(type="para", text="汉，云。")
                out, report = normalize_blocks([source], converter=lambda s: s.replace("汉", "漢").replace("云", "雲"),
                                               resolver=choose, options=options)
                want = ("漢" if traditional else "汉") + (", " if punctuation else "，") + ("雲" if yun else "云") + (". " if punctuation else "。")
                self.assertEqual(out[0].text, want)
                self.assertEqual([i["source"] for i in asked], ["云"] if yun else [])
                self.assertTrue(report["complete"])
                self.assertEqual(source.text, "汉，云。")

    def test_punctuation_only_does_not_need_opencc_or_ask_character_candidates(self):
        with patch("yeone_ocr.normalization._opencc_converter", side_effect=AssertionError("not needed")):
            out, report = normalize_blocks([Block(type="table", rows=[["髒，汉书。", "云雨；白术"]])],
                                           options=NormalizationOptions(traditional=False, yun=False,korean_forms=False))
        self.assertEqual(out[0].rows, [["髒, 汉书. ", "云雨; 白术"]])
        self.assertEqual(report["decisions"], [])
        self.assertTrue(report["complete"])

    def test_custom_rules_replace_defaults_in_order_with_offsets_and_protected_marks(self):
        rules = [{"find": "，", "replace": "::"}, {"find": "::", "replace": " / "}, {"find": "。", "replace": ""}]
        source = Block(type="para", text="甲，乙。〔甲，乙〕", spans=[(2, 3, "green")], memos=[(2, "乙")], anchors=[(2, "here")])
        out, report = normalize_blocks([source], options=NormalizationOptions(False, False, True, rules))
        self.assertEqual(out[0].text, "甲 / 乙〔甲，乙〕")
        self.assertEqual((out[0].spans, out[0].memos, out[0].anchors), ([(4, 5, "green")], [(4, "乙")], [(4, "here")]))
        self.assertTrue(report["custom_punctuation"])
        self.assertEqual([r["replace"] for r in report["punctuation_rules"]], ["::", " / ", ""])
        self.assertEqual(normalize_text("甲，乙。", options=NormalizationOptions(False, False, True, [])).text, "甲，乙。")

    def test_rules_are_validated_literal_data_and_default_copy_is_editable(self):
        defaults = default_punctuation_rules()
        defaults[0]["replace"] = "!"
        self.assertEqual(default_punctuation_rules()[0]["replace"], ", ")
        valid = validate_punctuation_rules({"rules": [{"find": ".*", "replace": ""}]})
        self.assertEqual(normalize_text("甲.*乙。", options=NormalizationOptions(False, False, True, valid)).text, "甲乙。")
        for bad in (None, {}, [{"find": "", "replace": "!"}], [{"find": "，"}],
                    [{"find": "云", "replace": "雲"}], [{"find": "，", "replace": ",", "regex": True}]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_punctuation_rules(bad)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_text(json.dumps({"rules": default_punctuation_rules()}, ensure_ascii=False), encoding="utf-8-sig")
            self.assertEqual(len(load_punctuation_rules(path)), len(default_punctuation_rules()))
            path.write_text("not JSON", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "규칙 파일"):
                load_punctuation_rules(path)


class HwpxNormalizedOutput(unittest.TestCase):
    def test_hwpx_preserves_format_runs_table_and_original_audit(self):
        from lxml import etree
        from hwpx import HwpxDocument
        from yeone_ocr.hwpx_builder import build_hwpx, HP
        source = [Block(type="para", text="甲，白術。乙", spans=[(3, 4, "green")], memos=[(3, "原文 術")]),
                  Block(type="table", rows=[["简体", "云雨"]])]
        blocks, report = normalize_blocks(source, resolver=lambda xs: {x["id"]: "朮" if x["source"] == "術" else "雲" for x in xs})
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "normalized.hwpx"
            build_hwpx(blocks, str(output))
            reopened = HwpxDocument.open(str(output))
            try:
                self.assertTrue(reopened.paragraphs)
            finally:
                reopened.close()
            with ZipFile(output) as archive:
                xml = etree.fromstring(archive.read("Contents/section0.xml"))
                runs = [(r.get("charPrIDRef"), "".join(t.text or "" for t in r.findall(HP + "t"))) for r in xml.iter(HP + "run")]
                self.assertTrue(any(text == "朮" for _, text in runs))
                self.assertIn("簡體", "".join(xml.itertext()))
                self.assertIn("雲雨", "".join(xml.itertext()))
                self.assertIn("原文 術", "".join(xml.itertext()))
                self.assertEqual(len(list(xml.iter(HP + "tbl"))), 1)
        self.assertEqual(source[0].text, "甲，白術。乙")
        self.assertEqual(report["blocks"][0]["before"], "甲，白術。乙")


if __name__ == "__main__":
    unittest.main()


class KoreanStandardForms(unittest.TestCase):
    """문서는 한국 표준 한자체(KS X 1001)로: 為→爲, 真→眞, 説→說. 간체→번체 뒤에 적용하고 보고서에 따로 남긴다."""

    def run_text(self, text, **options):
        from yeone_ocr.normalization import NormalizationOptions, _opencc_converter, _prepare_text
        return _prepare_text(text, _opencc_converter(), options=NormalizationOptions(**options))

    def test_forms_follow_the_korean_standard_and_are_reported(self):
        result = self.run_text("為之真説黄")
        self.assertEqual(result.text, "爲之眞說黃")
        stages = {(c["before"], c["after"]): c["stage"] for c in result.changes}
        self.assertEqual(stages[("為", "爲")], "korean_forms")
        self.assertEqual(stages[("真", "眞")], "korean_forms")
        self.assertEqual(stages[("黄", "黃")], "opencc_s2t")

    def test_switch_off_keeps_the_forms_read(self):
        self.assertEqual(self.run_text("為之真説", korean_forms=False).text, "為之真説")

    def test_user_msr_glyphs_are_not_unresolved_model_questions(self):
        def no_model(_items):
            raise AssertionError("Glyph normalization must not call an AI resolver")
        result = normalize_text("胎產，飲食，顏，脅，巔，痺。", resolver=no_model)
        self.assertEqual(result.text, "胎産, 飮食, 顔, 脇, 巓, 痹. ")
        self.assertFalse(result.proposals)
        self.assertFalse(result.review)
        self.assertEqual(normalize_text(result.text, resolver=no_model).text, result.text)

    def test_leaf_context_and_source_fidelity_mode(self):
        options = NormalizationOptions(editorial_simplified=True)
        text = "牛膝春夏用叶，枝叶，叶酸，叶公，叶韵，叶韻。"
        result = normalize_text(text, options=options)
        self.assertEqual(result.text, "牛膝春夏用葉, 枝葉, 葉酸, 葉公, 叶韻, 叶韻. ")
        self.assertEqual(normalize_text("用叶").text, "用叶")

    def test_default_hwpx_output_converts_both_reported_sentences(self):
        from yeone_ocr import cli
        from yeone_ocr.hwpx_builder import build_hwpx
        from lxml import etree
        args = cli.build_parser().parse_args(["build", "x.pdf"])
        source = Block(type="para", text="牛膝春夏用叶。經候胎產諸病。", spans=[(0, 2, "red")])
        out, report = normalize_blocks([source], options=cli.normalization_options(args))
        self.assertEqual(out[0].text, "牛膝春夏用葉. 經候胎産諸病. ")
        self.assertEqual(source.text, "牛膝春夏用叶。經候胎產諸病。")
        self.assertFalse(report["review"])
        self.assertIn((0, 2, "red"), out[0].spans)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "user-example.hwpx"
            build_hwpx(out, str(path), edited=True)
            with ZipFile(path) as z:
                xml = etree.fromstring(z.read("Contents/section0.xml"))
                text = "".join(xml.itertext())
                self.assertIn("牛膝春夏用葉", text)
                self.assertIn("經候胎産諸病", text)
                self.assertNotIn("用叶", text)
                self.assertNotIn("胎產", text)

    def test_korean_forms_alone_and_characters_left_to_context(self):
        self.assertEqual(self.run_text("為之", traditional=False, punctuation=False, yun=False).text, "爲之")
        self.assertEqual(self.run_text("当然有余").text, "当然有余")     # 当 → 當/噹, 余 → 餘/余: the context step decides
        self.assertEqual(self.run_text("〔為〕").text, "〔為〕")          # marks keep the reading

    def test_command_line_and_window_switch(self):
        from yeone_ocr import cli
        args = cli.build_parser().parse_args(["build", "x.pdf", "--no-korean-forms"])
        self.assertFalse(cli.normalization_options(args).korean_forms)
        args = cli.build_parser().parse_args(["build", "x.pdf"])
        self.assertTrue(cli.normalization_options(args).korean_forms)
        args = cli.build_parser().parse_args(["build", "x.pdf", "--no-normalize"])
        self.assertFalse(cli.normalization_options(args).enabled)


def test_simplified_only_letters_become_standard_in_a_simplified_book_without_a_reader():
    from yeone_ocr.blocks import Block
    from yeone_ocr.normalization import normalize_blocks
    book = [Block(type="para", text="药气过阴阳脏饮热凉补泻经脉黄连发汗")] * 5
    out, _ = normalize_blocks([*book, Block(type="para", text="酸胜甘, 百种, 昆虫, 漏芦")], resolver=None)
    assert out[-1].text == "酸勝甘, 百種, 昆蟲, 漏蘆"
    out, _ = normalize_blocks([Block(type="para", text="土旺則能胜溼")], resolver=None)
    assert "胜" in out[0].text                            # no sign of a simplified book: left to the reader
