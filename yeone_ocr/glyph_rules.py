"""Which printed form of a character this book uses (淸 or 清), as the user decided.

Stored with the book's own settings (book_settings.json) and applied to the output copy only: saved
readings and the editor keep what was read. One character for one, so marks and positions stay."""
from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

KEY = "glyph_rules"


class GlyphRuleError(ValueError):
    pass


def _han(char) -> bool:
    return len(char) == 1 and unicodedata.name(char, "").startswith(("CJK UNIFIED", "CJK COMPATIBILITY"))


def parse(value) -> tuple[dict, set]:
    """({read: printed}, {pairs printed both ways}) of "清>淸 尚=尙"."""
    change, mixed = {}, set()
    for part in str(value or "").replace(",", " ").split():
        sign = ">" if ">" in part else "="
        left, found, right = part.partition(sign)
        if not found or not _han(left) or not _han(right) or left == right:
            raise GlyphRuleError(f"자형 규칙은 「清>淸」(모두 바꿈)이나 「尚=尙」(섞여 있음)처럼 씁니다: {part}")
        if sign == "=":
            mixed.add(frozenset((left, right)))
        elif change.get(left, right) != right:
            raise GlyphRuleError(f"{left}을(를) 두 글자로 바꿀 수 없습니다.")
        else:
            change[left] = right
    if set(change) & set(change.values()):
        raise GlyphRuleError("바꾼 글자를 다시 바꾸는 규칙은 쓸 수 없습니다: " + " ".join(sorted(set(change) & set(change.values()))))
    if any(frozenset(pair) in mixed for pair in change.items()):
        raise GlyphRuleError("같은 글자를 '모두 바꿈'과 '섞여 있음'에 함께 둘 수 없습니다.")
    return change, mixed


def dump(change, mixed) -> str:
    return " ".join([f"{a}>{b}" for a, b in sorted(change.items())] + ["=".join(sorted(pair)) for pair in sorted(mixed, key=sorted)])


def load(work_dir) -> tuple[dict, set]:
    from .state import BOOK_SETTINGS
    try:
        data = json.loads((Path(work_dir) / BOOK_SETTINGS).read_text(encoding="utf-8-sig"))
        return parse(data.get(KEY) if isinstance(data, dict) else "")
    except (OSError, ValueError):
        return {}, set()


def save(work_dir, change, mixed) -> None:
    from .state import save_book_settings
    value = dump(change, mixed)
    parse(value)
    save_book_settings(work_dir, {KEY: value}, create=True)


def apply_record(record, change) -> int:
    """Rewrite the text of an output record in place; returns the characters changed."""
    table, count = str.maketrans(change), 0

    def fixed(text):
        nonlocal count
        new = text.translate(table) if isinstance(text, str) else text
        if new != text:
            count += sum(a != b for a, b in zip(text, new))
        return new
    for region in (record.get("merged") or {}).get("regions") or ():
        region["title_text"] = fixed(region.get("title_text"))
        for paragraph in region.get("paragraphs") or ():
            for column in paragraph.get("columns") or ():
                column["text"] = fixed(column.get("text"))
        for row in region.get("table_rows") or ():
            row["cells"] = [fixed(cell) for cell in row.get("cells") or ()]
    return count


def survey(texts) -> list[dict]:
    """Characters of the book that have another printed form: [{"forms": {char: count}, "standard"}],
    those read both ways first. ``texts``: the page texts. Simplified forms are listed only when the
    Traditional one occurs too: a Simplified book is not a question of printed forms."""
    from .korean_forms import KOREAN_FORMS
    from .normalization import _opencc_converter
    counts = Counter(char for text in texts for char in text)
    families = defaultdict(dict)
    for char, number in counts.items():
        standard = KOREAN_FORMS.get(char, char)
        if char in KOREAN_FORMS or standard in _STANDARD:
            families[standard][char] = number
    traditional = _opencc_converter()
    out = []
    for standard, forms in families.items():
        others = [c for c in forms if c != standard]
        if not others or len(forms) == 1 and traditional(others[0]) != others[0]:
            continue
        out.append({"standard": standard, "forms": {**forms, standard: forms.get(standard, 0)}, "both": len(forms) > 1})
    return sorted(out, key=lambda f: (not f["both"], -sum(f["forms"].values()), f["standard"]))


def _standards():
    from .korean_forms import KOREAN_FORMS
    return frozenset(KOREAN_FORMS.values())


_STANDARD = _standards()
