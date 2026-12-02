import pymupdf

from yeone_ocr.blocks import Block
from yeone_ocr.common_layout import apply_common_layout
from yeone_ocr.document_editing import exclude_marginalia, format_blocks
from yeone_ocr.hwpx_output_rules import HwpxOutputRules
from yeone_ocr.index_layout import mark_detached_index_entries
from yeone_ocr.schema import Column, PageReading, Paragraph, Region
from yeone_ocr.source_typography import measure_source_typography


def _region(name, text, bbox):
    return Region(id=name, kind='본문', bbox=bbox,
                  paragraphs=[Paragraph(columns=[Column(col_from_right=1, text=text)])])


def test_same_source_page_title_and_imprint_have_independent_output_starts():
    title = _region('title', '植物考释', [150, 400, 220, 600])
    imprint = _region('imprint', '图书在版编目（CIP）数据', [640, 80, 670, 450])
    reading = PageReading(pdf_page=1, regions=[title, imprint])
    record = {'pdf_page': 1, 'merged': reading.model_dump()}
    with pymupdf.open() as doc:
        doc.new_page()
        measure_source_typography([record], doc, infer_titles=True)
    tag = record['_common_layout_regions']['imprint']
    blocks, _ = apply_common_layout([Block('para', '植物考释', page=1),
                                     Block('para', '图书在版编目（CIP）数据', page=1, layout=tag)])
    assert blocks[1].layout['page_break_before']


def test_detached_index_numbers_keep_same_row_and_review_offsets():
    reading = PageReading(pdf_page=1, regions=[
        _region('label', '衡山……', [180, 95, 198, 184]),
        _region('refs', '213、 368-2', [181, 267, 200, 420]),
        _region('unrelated', '1159', [234, 270, 251, 350]),
    ])
    record = {'pdf_page': 1, 'merged': reading.model_dump()}
    with pymupdf.open() as doc:
        doc.new_page()
        doc.set_toc([[1, '地名索引', 1]])
        mark_detached_index_entries([record], doc)
    hints = record['_common_layout_regions']
    assert set(hints) == {'label', 'refs'}
    blocks, _ = format_blocks([
        Block('para', '213、 368-2', page=1, anchors=[(0, 'source')], layout=hints['refs']),
        Block('para', '衡山……', page=1, layout=hints['label']),
        Block('para', '1159', page=1),
    ])
    assert [(b.text, b.anchors) for b in blocks] == [('衡山\t213、 368-2', [(3, 'source')]), ('1159', [])]


def test_measured_folio_and_explicit_notes_are_kept_out_of_prose():
    reading = PageReading(pdf_page=1, regions=[
        _region('body', '正文引用〔3〕。【注】〔1〕甲。〔2〕乙。', [170, 80, 250, 850]),
        _region('folio', '— 52 —', [936, 500, 956, 586]),
    ])
    record = {'pdf_page': 1, 'merged': reading.model_dump()}
    exclude_marginalia([record])
    assert PageReading.model_validate(record['merged']).print_page == '52'
    assert [r['id'] for r in record['merged']['regions']] == ['body']
    blocks, _ = format_blocks([Block('para', '正文引用〔3〕。【注】〔1〕甲。〔2〕乙。')])
    assert [b.text for b in blocks] == ['正文引用〔3〕。', '【注】〔1〕甲。', '〔2〕乙。']
    assert [b.layout.get('source_layout_para') for b in blocks] == [None, 'footnote', 'footnote']
    disabled, _ = format_blocks([Block('para', '正文。【注】〔1〕甲。')], output_rules=HwpxOutputRules(footnote_groups=False))
    assert all('source_layout_para' not in b.layout for b in disabled)
