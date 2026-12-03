"""원본에 한글이 실렸는지 판정해 로컬 문서 종류(번체·간체 ↔ 한글·한자 혼용)가 맞는지 확인한다.

번체·간체 문서 종류의 로컬 엔진은 중국어 모델(chi_tra·chi_sim)만 쓴다. 한글을 읽지 못하고 모양이 비슷한
한자(口·是·日·品…)로 바꾸거나 빠뜨린다. 그 판독으로 만든 편집용·원본 배치 HWPX도 함께 깨진다.
판독 전에 원본의 근거를 보고 한글 책이면 한글·한자 혼용으로 읽게 한다.

근거 순서: ① 원본 PDF에 있던 다른 OCR의 글자층(연어OCR 자신의 층은 뺀다) → ② 글자층이 거의 없으면
설치된 Tesseract(kor+chi_tra)로 표본 쪽 1~2쪽을 읽는다. 어느 쪽도 근거가 없으면 판정하지 않는다(설정 유지).
모델·API 호출은 없다.
"""
from __future__ import annotations

import re

DETECTION_VERSION = 1
HANGUL = re.compile(r"[가-힣]")
HAN = re.compile(r"[㐀-䶿一-鿿豈-﫿]")

# 글자층(다른 OCR이 이미 읽어 둔 글)은 믿을 만하므로 문턱이 낮다. Tesseract 표본은 잡음이 있어 더 높다.
LAYER_MIN_CHARS, LAYER_MIN_HANGUL, LAYER_SHARE = 40, 20, 0.15
PROBE_MIN_HANGUL, PROBE_SHARE, PROBE_MIN_CONF = 30, 0.25, 60.0


def script_counts(text: str) -> tuple[int, int]:
    """(한글 음절 수, 한자 수)."""
    return len(HANGUL.findall(text or "")), len(HAN.findall(text or ""))


def _verdict(hangul: int, han: int, min_hangul: int, share: float) -> bool:
    return hangul >= min_hangul and hangul >= share * (hangul + han)


def sample_pages(pages, k: int = 8) -> list[int]:
    """고른 쪽 범위에서 앞 표지·목차를 피해 고르게 뽑는다."""
    pages = sorted(set(pages))
    if len(pages) <= k:
        return pages
    start = min(3, len(pages) // 10)
    rest = pages[start:]
    return sorted({rest[int(i * (len(rest) - 1) / (k - 1))] for i in range(k)})


def _layer_evidence(doc, pages, lock=None):
    from contextlib import nullcontext
    from .pdfio import text_layer

    hangul = han = 0
    for number in pages:
        try:
            with lock or nullcontext():
                text = text_layer(doc, number).plain()
        except Exception:
            continue
        a, b = script_counts(text)
        hangul += a; han += b
    if hangul + han < LAYER_MIN_CHARS:
        return None
    korean = _verdict(hangul, han, LAYER_MIN_HANGUL, LAYER_SHARE)
    return {"korean": korean, "source": "text_layer", "hangul": hangul, "han": han,
            "reason": f"원본 글자층 표본 {len(pages)}쪽: 한글 {hangul:,}자 · 한자 {han:,}자"}


def _probe_evidence(source, pages, engine_root=None, should_stop=None, recognize=None):
    """설치된 Tesseract(kor+chi_tra)로 표본 쪽을 읽는다. 엔진·언어팩이 없으면 None."""
    from ab_ocr import ocr

    try:
        info = ocr.doctor(engine_root=engine_root, should_stop=should_stop, reuse=True)
    except Exception:
        return None
    if not info.get("available") or not {"kor", "chi_tra"} <= set(info.get("languages") or ()):
        return None
    recognize = recognize or ocr.recognize_file
    hangul = han = 0
    read = []
    for number in pages:
        try:
            result = recognize(source, languages="kor+chi_tra", page_number=number, psm=3, dpi=200,
                               timeout=90.0, should_stop=should_stop, engine_root=engine_root)
        except ocr.OCRCancelled:
            raise
        except Exception:
            continue
        read.append(number)
        for word in result.words:
            confidence = word.get("confidence")
            if confidence is not None and confidence >= PROBE_MIN_CONF:
                a, b = script_counts(word.get("text", ""))
                hangul += a; han += b
    if not read or hangul + han < LAYER_MIN_CHARS:
        return None
    korean = _verdict(hangul, han, PROBE_MIN_HANGUL, PROBE_SHARE)
    return {"korean": korean, "source": "tesseract_probe", "hangul": hangul, "han": han,
            "reason": f"Tesseract(kor+chi_tra) 표본 {len(read)}쪽: 한글 {hangul:,}자 · 한자 {han:,}자"}


def detect_korean(doc, pages, *, source=None, engine_root=None, probe=True, lock=None, should_stop=None,
                  recognize=None) -> dict | None:
    """원본에 한글이 실렸는지. {"korean": bool, "source", "hangul", "han", "reason"} 또는 근거 없음 None."""
    sampled = sample_pages(pages)
    found = _layer_evidence(doc, sampled, lock)
    if found is None and probe and source is not None:
        middle = sampled[len(sampled) // 2: len(sampled) // 2 + 2] or sampled[:2]
        found = _probe_evidence(source, middle, engine_root, should_stop, recognize)
    return found


def ensure_profile(args, doc, work, pages, *, source=None, log=print, lock=None, should_stop=None, recognize=None):
    """번체·간체로 읽으려는 한글 책을 한글·한자 혼용으로 바꾼다. 판정 결과는 결과 폴더 state에 남긴다.

    판정은 원본마다 한 번(같은 판정 버전·같은 쪽 표본이면 state의 값을 다시 쓴다). 근거가 없으면 설정을 그대로 둔다.
    --no-local-profile-check 로 끌 수 있다. 돌려주는 값: 바꾸었으면 True."""
    profile = getattr(args, "local_profile", None)
    if profile not in ("traditional", "simplified") or not getattr(args, "local_profile_check", True):
        return False
    sampled = sample_pages(pages)
    state = work.load_state() if work is not None else {}
    cached = state.get("local_profile_detection")
    if (isinstance(cached, dict) and cached.get("version") == DETECTION_VERSION
            and cached.get("pages") == sampled and isinstance(cached.get("korean"), bool)):
        found = cached
    else:
        found = detect_korean(doc, pages, source=source, engine_root=getattr(args, "local_engine_root", None),
                              lock=lock, should_stop=should_stop, recognize=recognize)
        if found is not None and work is not None:
            state = work.load_state()
            state["local_profile_detection"] = {"version": DETECTION_VERSION, "pages": sampled, **found}
            work.save_state(state)
    if not found or not found.get("korean"):
        return False
    label = "번체·한문" if profile == "traditional" else "간체·중문"
    log(f"⚠ 문서 종류 자동 보정: 원본에 한글이 있습니다({found.get('reason')}). "
        f"'{label}' 설정의 로컬 엔진은 중국어 모델만 써서 한글을 읽지 못하므로(口·是·日 같은 한자로 바뀌거나 빠짐) "
        f"이번 인식은 '한글·한자 혼용'으로 읽습니다. 이전 설정으로 읽은 쪽은 다시 읽습니다. "
        f"끄려면 --no-local-profile-check")
    args.local_profile = "mixed"
    args._local_profile_corrected = profile
    return True


def mismatch_warning(records, state) -> str | None:
    """한글 책을 번체·간체 문서 종류로 읽은 판독 기록으로 문서를 만들려 할 때의 경고(문서는 그대로 만든다)."""
    found = (state or {}).get("local_profile_detection")
    if not isinstance(found, dict) or not found.get("korean"):
        return None
    wrong = [record.get("pdf_page") for record in records
             if ((record.get("local_first") or {}).get("profile") in ("traditional", "simplified"))]
    if not wrong:
        return None
    pages = ", ".join(str(n) for n in wrong[:8]) + (f" 외 {len(wrong) - 8}쪽" if len(wrong) > 8 else "")
    return (f"⚠ 경고: 원본에 한글이 있는데({found.get('reason')}) {len(wrong)}쪽({pages})은 번체·간체 문서 종류(중국어 모델)로 "
            f"읽은 판독입니다. 한글이 한자로 바뀌거나 빠져 있습니다. [한 번에 인식]을 다시 실행하면 "
            f"'한글·한자 혼용'으로 다시 읽습니다(설정 → 로컬 문서 종류).")
