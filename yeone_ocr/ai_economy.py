"""One AI reading a page, by the model that made the fewest mistakes for its price.

The local engine does not write the text here; it only points at characters it saw differently, which are
painted for a person. While that model's plan is at its limit the other plans read provisionally.
Measured on 47 clean pages and 9 degraded on purpose: docs/LOCAL_FIRST.md."""
from __future__ import annotations

ECONOMY_VERSION = "ai-economy-v1"                        # part of a finished page's key: changing it reads every page again
LEVELS = {"economy": "절약", "precise": "정밀"}
READER = ("opus", "medium")                              # (model alias, effort) of the Claude program
SECOND = ("sonnet", "low")                               # the precise level's other reading: another model, other mistakes
NOISE, CONTRAST = 3.0, 150                               # clean pages: 0 and 185-255; poor ones: 5-8 and 80-118
PROVISIONAL_MARKS = 400                                  # differences between two plans' readings that are painted
SHORT = 0.5                                              # less text than this share of the engine's: part is missing
NOISY_ENGINE = 12                                        # objections per thousand; above it the engine is the bad reader (measured: 14-18, up to 11 elsewhere)


def page_quality(image) -> dict:
    """{"contrast", "noise", "hard"} of a page picture."""
    import numpy as np
    gray = np.asarray(image.convert("L"), dtype=np.int16)
    contrast = float(np.percentile(gray, 60) - np.percentile(gray, 1))
    if min(gray.shape) < 3:
        return {"contrast": contrast, "noise": 0.0, "hard": False}
    around = gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:] - 4 * gray[1:-1, 1:-1]
    noise = float(np.median(np.abs(around)))
    blank = int(np.count_nonzero(gray < 128)) == 0 and contrast < 20
    return {"contrast": round(contrast, 1), "noise": round(noise, 1),
            "hard": not blank and (noise >= NOISE or contrast < CONTRAST)}


def is_claude(name) -> bool:
    return any(word in str(name or "").lower() for word in ("claude", "opus", "sonnet", "haiku", "fable"))


def _spans(indices):
    out = []
    for i in sorted(indices):
        if out and out[-1][1] == i:
            out[-1][1] = i + 1
        else:
            out.append([i, i + 1])
    return [tuple(span) for span in out]


GRAVE = frozenset("一二三四五六七八九十百千半兩两錢钱分斤升合斗枚倍"      # a dose ...
                  "不無无勿莫未非毋忌禁"                                  # ... or a denial: another meaning altogether
                  "0123456789")
SURE = 3                                                 # equal characters on both sides that make the engine a witness
GAP = 6                                                  # longer differences are the engine's order or its failures


def grave_places(mine, engine) -> set:
    """Positions where the engine, right on both sides, has or lacks a dose or a denial, or has a few Chinese
    characters more. One reading alone cannot notice these by itself, however different the glyphs look."""
    import difflib
    from .ai_check import _fold, _squeeze
    other = _squeeze(engine)
    blocks = difflib.SequenceMatcher(None, _fold(mine), _fold(other), autojunk=False).get_matching_blocks()
    out = set()
    for before, after in zip(blocks, blocks[1:]):
        a0, a1, b0, b1 = before.a + before.size, after.a, before.b + before.size, after.b
        if before.size < SURE or after.size < SURE or max(a1 - a0, b1 - b0) > GAP or a0 >= len(mine):
            continue
        ours, theirs = mine[a0:a1], other[b0:b1]
        han = sum("\u3400" <= c <= "\u9fff" for c in theirs)
        if [c for c in ours if c in GRAVE] != [c for c in theirs if c in GRAVE] or (not ours and han >= 2):
            out.update(range(a0, a1) if ours else (a0 - 1, a0))          # missing here: the characters beside the gap
    return out


def open_places(text, uncertain, engine) -> tuple:
    """([start, end) without whitespace that a person should compare with the print,
    whether the engine was too poor a reader here for its look-alikes to be used)."""
    from .ai_check import _squeeze, doubts
    from .ai_page import _uncertain_indices
    mine = _squeeze(text)
    marked = set(_uncertain_indices(mine, uncertain))
    room = max(8, len(mine) * NOISY_ENGINE // 1000)
    items, _long = doubts(text, None, uncertain, engine, limit=room + 1)
    unused = len(items) > room
    if not unused:
        marked.update(i for item in items for i in range(item["start"], item["end"]))
    return _spans(marked | grave_places(mine, engine)), unused


def without_pen(image, log=lambda _message: None):
    """The page picture without the lines a reader drew in the book; None without such lines (or without OpenCV)."""
    try:
        from ab_ocr.pen_lines import without_pen as lift
        return lift(image)
    except Exception as exc:                             # a page is never lost for its second look
        log(f"밑줄을 찾지 못해 한 번만 읽습니다 — {type(exc).__name__}")
        return None


def _look_again(first, plain, image, read, *, raw, direction, client, model, cache_dir, on_request, should_stop, log):
    """``first`` corrected where the picture without pen lines reads otherwise: each place is enlarged from the page as
    it is and asked about. None when the second look did not come about; the first reading then stands as on any page."""
    from .ai_check import _agree, agreement, check_page, doubts
    from .comparison_ai import AIReviewCancelled
    try:
        second = read(plain)
    except AIReviewCancelled:
        raise
    except (RuntimeError, TimeoutError, ValueError, OSError) as exc:
        log(f"밑줄이 있는 쪽의 두 번째 판독 실패 — {exc} (한 번 읽은 글을 씀)")
        return None
    if not is_claude(second["model"]) or should_stop():
        return None
    try:
        found = check_page(image, first, second, raw, direction=direction, client=client, model=model,
                           cache_dir=cache_dir, on_request=on_request, should_stop=should_stop, objections=False)
    except AIReviewCancelled:
        raise
    except (RuntimeError, TimeoutError, OSError) as exc:  # both readings are there: where they differ a person looks
        log(f"글자 재확인 실패 — {exc} (다르게 읽힌 곳을 표시함)")
        items, long = doubts(first["text"], second["text"])
        ratio = agreement(first["text"], second["text"])
        found = {**first, "verified": _agree(first["text"], second["text"], ratio, long), "agreement": round(ratio, 4),
                 "open": [(i["start"], i["end"]) for i in items] + [(a, max(b, a + 1)) for a, b, _other in long],
                 "checks": [], "check_usage": {}, "check_calls": 0, "check_failure": str(exc)}
    if not found["verified"]:                            # lines read in another order: nothing to learn from
        log("밑줄을 지운 그림의 판독이 크게 달라 원본 그림의 글을 씁니다.")
        return None
    usage = {}
    for part in (first.get("usage"), second.get("usage"), found["check_usage"]):
        for name, value in (part or {}).items():
            if type(value) in (int, float):
                usage[name] = usage.get(name, 0) + value
    return {**found, "usage": usage, "calls": 2 + found["check_calls"], "cached": bool(first.get("cached") and second.get("cached") and found.get("check_cached"))}


def read_economy(image, *, raw, direction, profile, client, cache_dir=None, on_request=None, retry_invalid=None,
                 should_stop=lambda: False, log=lambda _message: None, pen=False):
    """The page read once; None when the answer cannot stand alone (the caller then reads precisely).

    pen: a page a reader has written on is read once more without the lines. Measured on 56 such pages it took
    2.5 requests a page instead of one, and 27 wrong characters were left instead of 30: only when asked for."""
    from .ai_check import _squeeze, textless
    from .ai_page import SECOND_STRIP, read_page
    engine = (raw or {}).get("text") or ""
    model, effort = READER
    def read(picture):
        return read_page(picture, direction=direction, profile=profile, client=client, model=model, effort=effort,
                         cache_dir=cache_dir, on_request=on_request, retry_invalid=retry_invalid, strip=SECOND_STRIP,
                         blank_ok=not _squeeze(engine), reuse=lambda saved: is_claude(saved.get("model")))
    first = read(image)
    mine = _squeeze(first["text"])
    if not is_claude(first["model"]):
        log("다른 구독이 답해 두 번 읽기로 바꿉니다.")
        return None
    if len(mine) < SHORT * len(_squeeze(engine)):
        log("AI 글이 로컬 엔진 글보다 크게 짧아 두 번 읽기로 확인합니다.")
        return None
    places, unused = open_places(first["text"], first.get("uncertain"), engine)
    if not mine:
        return textless([first, read_page(image, direction=direction, profile=profile, client=client, model=model, effort=effort,
                                          cache_dir=cache_dir, on_request=on_request, retry_invalid=retry_invalid)], raw, log)
    plain = without_pen(image, log) if pen else None
    again = plain and _look_again(first, plain, image, read, raw=raw, direction=direction, client=client, model=model,
                                  cache_dir=cache_dir, on_request=on_request, should_stop=should_stop, log=log)
    if again:
        # Two readings speak for this text. The engine's look-alikes (enlarged and asked about, none of 222 was
        # right) are not painted; a dose or a denial it saw otherwise is.
        text = _squeeze(again["text"])
        doubted = open_places(again["text"], first.get("uncertain"), "")[0]
        if len(text) == len(mine):                       # a phrase with one character corrected is still in doubt
            doubted = doubted + open_places(first["text"], first.get("uncertain"), "")[0]
        marked = {i for a, b in [*doubted, *again["open"]] for i in range(a, b)} | grave_places(text, engine)
        return {**again, "economy": ECONOMY_VERSION, "quality": page_quality(image), "pen": True,
                "open": _spans(i for i in marked if i < len(text)), "engine_unused": unused}
    return {**first, "verified": bool(mine), "economy": ECONOMY_VERSION, "quality": page_quality(image),
            "open": places, "engine_unused": unused, "checks": [], "calls": 1, **({"pen": True} if plain else {})}


def read_provisional(image, *, raw, direction, profile, clients, cache_dir=None, on_request=None, retry_invalid=None,
                     log=lambda _message: None):
    """The page read by the other plans while the measured one is at its limit, to be read again later.

    ``clients``: [(plan name, client, model name), ...]. The first that answers gives the text; the next one
    only shows where it read otherwise. None when nobody answered. Measured on stored readings of the same 20
    pages: 2.2 wrong characters a clean page and 11 a poor one, of which 0.8 and 4 are among the marks."""
    from .ai_check import _squeeze, doubts
    from .ai_page import SECOND_STRIP, read_page
    readings = []
    for name, client, model in clients:
        try:
            reading = read_page(image, direction=direction, profile=profile, client=client, model=model, cache_dir=cache_dir,
                                on_request=on_request, retry_invalid=retry_invalid, strip=SECOND_STRIP)
        except (RuntimeError, TimeoutError, ValueError, OSError) as exc:
            log(f"{name} 임시 판독 실패 — {exc}")
            continue
        if _squeeze(reading["text"]):
            readings.append((name, reading))
        if len(readings) == 2:
            break
    if not readings:
        return None
    (name, first), others = readings[0], readings[1:]
    engine = (raw or {}).get("text") or ""
    if len(_squeeze(first["text"])) < SHORT * len(_squeeze(engine)):
        log("임시 판독이 로컬 엔진 글보다 크게 짧아 쓰지 않습니다.")
        return None
    places, unused = open_places(first["text"], first.get("uncertain"), engine)
    marked = {i for a, b in places for i in range(a, b)}
    for _name, other in others:
        items, long = doubts(first["text"], other["text"], limit=PROVISIONAL_MARKS)
        marked.update(i for item in items if item["kind"] == "readings" for i in range(item["start"], item["end"]))
        marked.update(i for a, b, _text in long for i in range(a, max(b, a + 1)))
    size = len(_squeeze(first["text"]))
    return {**first, "verified": True, "economy": ECONOMY_VERSION, "provisional": [n for n, _reading in readings],
            "open": _spans(i for i in marked if i < size), "engine_unused": unused, "checks": [],
            "quality": page_quality(image), "calls": len(readings), "cached": all(r.get("cached") for _n, r in readings)}


def read_by_api(image, *, client, model, **asked):
    """The page through an API key: read once, as each reading is paid for, and final."""
    result = read_provisional(image, clients=[("API", client, model)], **asked)
    if result is not None:
        result.pop("provisional")
        result["by_api"] = True
    return result
