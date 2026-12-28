"""HWPX appearance settings. Only explicit choices travel with a book."""
import json
import math
import unicodedata

from .book_font import FACE

GROUPS = {
    "title": "책 제목", "chapter": "권·장 제목", "section": "분류·소제목",
    "item": "항목·약재명", "note": "소문·주석", "summary": "약성 개요",
    "toc": "차례·색인", "caption": "그림 설명", "quote": "인용",
}
SCRIPTS = ("hangul", "hanja", "latin", "other", "symbol", "japanese", "user")
FONTS = (*SCRIPTS, "heading_hangul", "heading_hanja")
DEFAULTS = {
    "body": 11.5, "line": 165, "review": False, "running": True, "cover": True, "contents": True, "tracking": 0, "ratio": 100,
    "indent": 1, "before": 0, "after": 2.2, "align": "JUSTIFY",
    **dict.fromkeys(SCRIPTS, FACE),
    "paper": "A4", "margin_left": 25, "margin_right": 25, "margin_top": 22, "margin_bottom": 20,
}
TITLE = "book_title"          # one book's own, never a common setting
KEY = "hwpx_document_format"
PRESET_KEY = "document_format_presets"
LEGACY = {"body": "hwpx_body_pt", "line": "hwpx_line_percent", "review": "hwpx_publication_review_colors"}
PRESETS = {
    "한의학 고전": {
        "hangul": "KoPubWorld바탕체 Medium", "hanja": "Source Han Serif TC Medium",
        "symbol": "Source Han Serif TC Medium", "latin": "Times New Roman", "other": "Times New Roman",
        "heading_hanja": "Source Han Serif TC SemiBold", "body": 12, "line": 170, "indent": 1, "after": 3,
        "chapter_align": "CENTER", "chapter_pt": 18, "item_pt": 14, "item_bold": True,
        "summary_align": "CENTER", "note_pt": 10,
    },
    "국문 학술서": {
        "hangul": "KoPubWorld바탕체 Medium", "latin": "Times New Roman", "other": "Times New Roman",
        "body": 11, "line": 170, "indent": 1, "align": "JUSTIFY", "caption_pt": 9.5, "quote_pt": 10,
        "heading_hangul": "맑은 고딕", "chapter_pt": 17, "chapter_align": "CENTER",
    },
    "소형 단행본": {
        "paper": "A5", "margin_left": 18, "margin_right": 18, "margin_top": 18, "margin_bottom": 16,
        "body": 10.5, "line": 160, "indent": 1, "after": 2, "title_pt": 20, "chapter_pt": 16,
        "note_pt": 9, "caption_pt": 9,
    },
}

_LIMITS = {
    "body": (9, 15), "line": (140, 200), "tracking": (-10, 10), "ratio": (85, 115),
    "indent": (0, 3), "before": (0, 50), "after": (0, 50),
    **dict.fromkeys(("margin_left", "margin_right", "margin_top", "margin_bottom"), (10, 40)),
}
_ROLE_LIMITS = {"pt": (7, 42), "line": (100, 220), "before": (0, 60), "after": (0, 60)}


def valid_name(value, limit=80):
    return (isinstance(value, str) and 0 < len(value.strip()) <= limit
            and all(unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Zl", "Zp")
                    and c not in "\ufffe\uffff" for c in value))


def _check(key, value):
    group, separator, field = key.partition("_")
    role = group in GROUPS and bool(separator)
    if key in FONTS and valid_name(value):
        return value.strip()
    if key == TITLE and valid_name(value, 40):
        return value.strip()
    if key in ("review", "running", "cover", "contents") or (role and field == "bold"):
        if type(value) is bool:
            return value
    if key == "align" or (role and field == "align"):
        if value in ("LEFT", "JUSTIFY", "CENTER", "RIGHT"):
            return value
    if key == "paper" and value in ("A4", "B5", "A5"):
        return value
    limits = _ROLE_LIMITS.get(field) if role else _LIMITS.get(key)
    if limits and type(value) in (int, float) and limits[0] <= value <= limits[1] and math.isfinite(value):
        if key in ("body", "indent") and value * 2 != int(value * 2):
            raise ValueError
        if key in ("line", "tracking", "ratio") or field == "line":
            if value != int(value):
                raise ValueError
            return int(value)
        return value
    raise ValueError


def clean(values, strict=True):
    """Keep omissions distinct from zero or false. Never trust imported book settings."""
    result = {}
    if not isinstance(values, dict):
        if strict:
            raise ValueError("문서 서식을 항목별로 지정하세요.")
        return result
    for key, value in values.items():
        if isinstance(value, str) and not value.strip():
            continue
        try:
            if not isinstance(key, str):
                raise ValueError
            result[key] = _check(key, value)
        except ValueError:
            if strict:
                raise ValueError(f"문서 서식 항목이나 값이 올바르지 않습니다 ({str(key)[:48]}).") from None
    return result


def parse(text):
    return clean(json.loads(text))


def common(cfg):
    """Read old flat config values as well as custom typography."""
    values = clean(cfg.get(KEY), strict=False)
    for key, old in LEGACY.items():
        values[key] = clean({key: cfg.get(old)}, strict=False).get(key, DEFAULTS[key])
    return values


def common_settings(values):
    checked = clean(values)
    return {KEY: {k: v for k, v in checked.items() if k not in LEGACY},
            **{old: checked.get(k, DEFAULTS[k]) for k, old in LEGACY.items()}}


def book(raw):
    """An explicitly empty map restores inheritance, including in migrated books."""
    if isinstance(raw.get(KEY), dict):
        return clean(raw[KEY], strict=False)
    return clean({k: raw[old] for k, old in LEGACY.items() if old in raw}, strict=False)


def book_settings(values):
    checked = clean(values)
    return {KEY: checked, **{old: checked[k] for k, old in LEGACY.items() if k in checked}}


def custom_presets(cfg):
    saved = cfg.get(PRESET_KEY)
    if not isinstance(saved, dict):
        return {}
    return {name: clean(values, strict=False) for name, values in saved.items()
            if valid_name(name, 36) and name not in PRESETS and isinstance(values, dict)}
