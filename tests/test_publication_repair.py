"""No external AI calls. The injected model may select line ids and roles only."""
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pymupdf
import pytest

from _hwpx_fixtures import rec, text_region
from yeone_ocr import publication_repair as repair


def entry(i, role):
    return dict(id=i, role=role)


def apply(*entries):
    return dict(page=2, decision="apply", starts=list(entries))


def draft(*lines):
    record = rec(2, [text_region(str(i), [t], box=(.10, .1+i*.04, .9, .13+i*.04))
                     for i, t in enumerate(lines)])
    return record, [SimpleNamespace(text="".join(lines))]


def suggest(record, selected, response, *, client=None, stop=lambda: False, provider="chatgpt"):
    notes = []
    if client is None:
        client = Mock()
        client.request.return_value = json.dumps(response), True
    with pymupdf.open() as pdf:
        pdf.new_page()
        page = pdf.new_page()
        result = repair.request_repair(page, record, selected, "private-error", provider,
                                       stop, client=client, log=notes.append)
    return result, client.request, notes


def test_page_scoped_ocr_and_image_only_local_edition_preserves_characters():
    record, selected = draft("[附三]本草圖", "說明", "書中所見，", "附於此。")
    # A corrector changed punctuation in the editor. Send only the raw OCR.
    selected[0].text = "[附三]本草圖說明書中所見, 附於此. "
    record["secret"] = "other document"
    selected[0].style = "private-style"
    record["merged"]["regions"][0]["id"] = "secret-id"
    response = apply(entry(1, "부록 제목"), entry(2, "부록 소제목"), entry(3, "본문"))
    result, request, _ = suggest(record, selected, response)
    assert result == [("부록 제목", "[附三]本草圖"), ("부록 소제목", "說明"),
                      ("본문", "書中所見, 附於此.")]
    request.assert_called_once()
    call = request.call_args.kwargs
    assert len(call["images"]) == 1 and call["images"][0].startswith(b"\x89PNG")
    assert all(t not in call["prompt"] for t in ("private", "secret", "other document", "附於此."))
    prompt = json.loads(call["prompt"])
    assert set(prompt) == {"page", "regions", "instruction"}
    assert prompt["page"] == 2
    assert prompt["regions"][-1] == {"id": 4, "text": "附於此。"}
    assert all(set(r) == {"id", "text"} for r in prompt["regions"])


@pytest.mark.parametrize("field", ["page", "merged", "foreign", "table", "two-columns", "vertical",
                                   "reference_changed", "provider"])
def test_skip_before_any_ai_call_when_page_is_not_safe(field):
    record, selected = draft("文字保持", "原文第一項。", "圖333 參考")
    if field == "page":
        record["pdf_page"] = 1
    elif field == "merged":
        record["merged"]["pdf_page"] = 3
    elif field == "foreign":
        selected[0].text += "이웃 페이지의 문장"
    elif field == "table":
        record["merged"]["regions"][0]["kind"] = "단순표"
    elif field == "two-columns":
        record, selected = draft("1.甲", "3.乙", "2.丙", "4.丁")
    elif field == "vertical":
        record["mode"] = "vertical"
    elif field == "reference_changed":
        selected[0].text = selected[0].text.replace("333", "334")
    result, request, _ = suggest(record, selected, {}, provider=None if field=="provider" else "chatgpt")
    assert result is None
    request.assert_not_called()


@pytest.mark.parametrize("invalid", [
    apply(), apply(entry(2, "본문")), apply(entry(True, "본문")), apply(entry(1, "쪽머리")),
    apply(entry(1, "본문"), entry(4, "본문")), apply(entry(1, "본문"), entry(1, "본문")),
    apply(entry(1, "본문"), entry(3, "본문"), entry(2, "인용")),
    apply(dict(id=1, role="본문", text="replacement")),
    apply(entry(1, "본문")) | {"page": 1}, apply(entry(1, "본문")) | {"decision": "hold"},
    apply(entry(1, "본문")) | {"extra": "untrusted"}, apply(entry(1, "부록 제목")),
    apply(entry(1, "참고문헌")), [], None,
])
def test_untrusted_model_cannot_drop_replace_or_reorder_a_span(invalid):
    record, selected = draft("첫번째", "두번째", "세번째")
    result, request, _ = suggest(record, selected, invalid)
    request.assert_called_once()
    assert result is None


def test_caption_boundary_is_mandatory_and_printed_folio_not_sent():
    record, selected = draft("앞 문장", "圖13 原圖", "[1]주석", "32")
    record["merged"]["regions"][-1]["kind"] = "쪽번호"
    selected[0].text = selected[0].text[:-2]
    for proposal in [apply(entry(1, "본문")), apply(entry(1, "본문"), entry(2, "장제목"))]:
        assert suggest(record, selected, proposal)[0] is None
    result, request, _ = suggest(record, selected,
                                 apply(entry(1, "본문"), entry(2, "그림 설명"), entry(3, "주석")))
    assert result == [("본문", "앞 문장"), ("그림 설명", "圖13 原圖"), ("주석", "[1]주석")]
    assert len(json.loads(request.call_args.kwargs["prompt"])["regions"]) == 3


def test_numbered_references_cannot_be_merged_with_their_neighbour():
    rec1, selected = draft("8.論說", "1997; 22.", "9.時間 1998; 34.", "10.圖像 1999; 46.")
    assert suggest(rec1, selected, apply(entry(1, "참고문헌")))[0] is None
    proposal = apply(*(entry(i, "참고문헌") for i in (1, 3, 4)))
    assert suggest(rec1, selected, proposal)[0] == [
        ("참고문헌", "8.論說1997; 22."), ("참고문헌", "9.時間 1998; 34."),
        ("참고문헌", "10.圖像 1999; 46.")]


def test_distinct_notes_survive_wrapped_lines_and_unsupported_caption_is_refused():
    record, selected = draft("[1] 설명", "의 끝.", "[2] 세부 설명")
    assert suggest(record, selected, apply(entry(1, "주석")))[0] is None
    assert suggest(record, selected, apply(entry(1, "그림 설명"), entry(3, "주석")))[0] is None
    assert suggest(record, selected, apply(entry(1, "주석"), entry(3, "주석")))[0] == [
        ("주석", "[1] 설명의 끝."), ("주석", "[2] 세부 설명")]


def test_abort_network_failure_and_partial_reply_do_not_retry():
    record, selected = draft("본문", "서명")
    client = Mock()
    client.request.side_effect = RuntimeError("private provider log")
    result, request, notes = suggest(record, selected, {}, client=client)
    assert result is None and "private" not in "".join(notes)
    request.assert_called_once()
    client.request.side_effect = None
    client.request.return_value = json.dumps(apply(entry(1, "본문"))), False
    assert suggest(record, selected, {}, client=client)[0] is None
    with pytest.raises(InterruptedError):
        suggest(record, selected, {}, client=client, stop=lambda: True)
    assert request.call_count == 2
    with pytest.raises(InterruptedError):
        suggest(record, selected, {}, client=client, stop=lambda: request.call_count == 3)
    assert request.call_count == 3


def test_uses_only_the_requested_provider():
    record, selected = draft("문장", "날짜")
    with pymupdf.open() as pdf, patch("yeone_ocr.subscriptions.model", return_value="test"), \
            patch("yeone_ocr.subscriptions.client") as provider:
        pdf.new_page()
        provider.return_value.request.return_value = json.dumps(apply(entry(1, "본문"), entry(2, "날짜"))), True
        result = repair.request_repair(pdf.new_page(), record, selected, "", "chatgpt", lambda:False)
        provider.assert_called_once_with("chatgpt")
        provider.return_value.request.assert_called_once()
        assert result == [("본문", "문장"), ("날짜", "날짜")]
