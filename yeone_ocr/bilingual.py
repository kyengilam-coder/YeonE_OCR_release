"""Classical Chinese text and its Korean translation, told apart for the typeset document.

Many Korean books print a passage of classical Chinese and its translation in the same type, one after
the other or even in one paragraph. The script says which is which: the original is written in Chinese
characters alone (or with the short Korean particles of a reading aid), the translation in Korean.
A book counts as such an edition only when the original is followed by Korean several times; elsewhere,
and in books without Korean, nothing is told apart. No character is changed or moved.
"""
from __future__ import annotations

import re

ORIGINAL, TRANSLATION, COMMENT, NOTE = "원문", "번역문", "해설", "주석"
BODY = {"본문", "계속", "작은 본문", "큰 본문"}
_HAN = "\u3400-\u9fff\uf900-\ufaff\U00020000-\U0003ffff"
HAN = re.compile(f"[{_HAN}]")
KOREAN = re.compile("[가-힣]")
_OPENERS = {"(": ")", "（": "）", "[": "]", "［": "］", "「": "」", "『": "』", "《": "》", "〈": "〉", "“": "”", "‘": "’", "【": "】", "〔": "〕"}
_CLOSERS = set(_OPENERS.values())
# The particles written between the characters of an original to help reading it (懸吐).
_READING = re.compile(r"(?:하|이|호|으로|로|라|니|고|며|면|나|에|에는|은|는|을|를|와|과|의|야|여|도|요|오|되|든|커|대|들|시|자|잇|리|어|언|가|인|어든|거든|거늘|어늘"
                      r"|하고|하며|하면|하니|하야|하여|하나|하되|하라|하라고|하니라|하나니|하나니라|하리라|하리니|하노라|하느니라|하도다|하더라|하더니|하시니|하사|하거든|하거늘|하거니와|한대|한데|할새|할지라|할지니라|할지어다"
                      r"|이라|이니|이니라|이며|이면|이요|이오|이나|이로되|이로다|이리오|이리요|이어늘|이어든|이언정|이거늘|이거든|이라도|이라야|이라하니라|이라하니|이라하고|인대|인데|이면은|로다|로되|로서|으로써|로써|라야|라도|라하니라|라하고|라하니"
                      r"|니라|나니|나니라|도다|리오|리요|리라|하리오|하리요|하면은|에서|에도|이로소이다|호대|호되|호라|토다|언마는|건마는)")
_DOSE = re.compile(rf"[一二三四五六七八九十半兩两各\d]\s*(?:錢|钱|兩|两|分|斤|升|合|枚|箇|個|个|片|匙|貼|g|㎎|㎖|돈|냥)")
_MARK = re.compile(r"^[\[［【〔(（<〈]\s*(?:(?P<original>原文|원문|經文|경문|本文)|(?P<translation>譯文|譯|國譯|直譯|意譯|번역문?|국역|직역|의역|역문|풀이)"
                   r"|(?P<note>註|注|譯註|譯注|註解|注解|脚註|주|역주|주석|주해)|(?P<comment>解說|解說文|評|按|案|해설|평|강의|해의|解義|講義))\s*[\]］】〕)）>〉]")
_LABEL = re.compile(r"^\s*(?:(?:[가-하]|[一二三四五六七八九十]{1,3}|[甲乙丙丁戊己庚辛壬癸]|\d{1,3})[.),、．]|[(（](?:[가-하]|\d{1,2}|[一二三四五六七八九十]{1,3})[)）]|[○◎●■□◇◆※*])\s*")
_LINKS = re.compile("[之也而矣焉哉曰者則乎於]")
_PARTICLES = re.compile("[之也而則矣乎者以不無其於曰焉哉故是爲為所與]")


def _literary(text):
    """Chinese characters that make sentences, not a list of drugs, names, books or dates."""
    phrases = [p for p in re.split(rf"[^{_HAN}]+", text) if p]
    if len(phrases) >= 3 and all(len(p) <= 4 for p in phrases) and not _LINKS.search(text):
        return False
    verse = len(phrases) >= 2 and len({len(p) for p in phrases}) == 1 and len(phrases[0]) in (5, 7)
    return verse or bool(_PARTICLES.search(text))


def _units(text):
    """[(start, end)] of the sentences of ``text``; a sentence never ends inside brackets."""
    out, stack, start, i = [], [], 0, 0
    while i < len(text):
        char = text[i]
        if char in _OPENERS:
            stack.append(_OPENERS[char])
        elif stack and char == stack[-1]:
            stack.pop()
        elif char in "。.!?！？" and not stack and not (char == "." and text[i - 1:i].isdigit()):
            while i + 1 < len(text) and text[i + 1] in "。.!?！？」』”’)）":
                i += 1
            while i + 1 < len(text) and text[i + 1].isspace():
                i += 1
            out.append((start, i + 1))
            start = i + 1
        i += 1
    if start < len(text):
        out.append((start, len(text)))
    return out


def is_original(text):
    """Classical Chinese: Chinese characters alone, or with nothing but the particles of a reading aid."""
    han, korean = len(HAN.findall(text)), len(KOREAN.findall(text))
    if han < 4 or len(_DOSE.findall(text)) >= 2 or len(re.findall(r"[A-Za-z0-9]", text)) > 0.3 * han:
        return False
    if not korean:
        return True
    if korean > 0.7 * han:
        return False
    runs = re.findall(r"[가-힣]+", text)
    # Modern Korean sets its nouns and stems in Chinese characters too: its endings give it away.
    if re.search(r"[가-힣](?:다|까|요)[.?!]?\s*$", text) and not re.search(r"(?:로다|도다|토다|이다|하다|소이다)[.?!]?\s*$", text) or re.search(
            r"(?:하는|한다|했|있|없|된다|되는|것|때|그|또|및|에게|부터|까지|처럼|보다|이다|입니|합니)", text):
        return False
    # Two characters or more between one particle and the next: a phrase was read, not a noun declined.
    phrases = [len(HAN.findall(p)) for p in re.split(r"[가-힣]+", text) if HAN.search(p)]
    literary = sum(bool(re.fullmatch(r"(?:.*(?:니라|이니|하니|이라|하고|하며|이요|이오|이면|하면|이로다|로다|하나니|하야|호대|어늘|거늘|이언정|어든|거든|한대|할새|이나|하라|이며))", r)) for r in runs)
    return all(_READING.fullmatch(r) for r in runs) and sum(phrases) >= 3 * len(phrases) and literary >= 0.4 * len(runs)


def is_korean(text):
    korean = len(KOREAN.findall(text))
    return korean >= 4 and korean >= 0.2 * len(HAN.findall(text)) and not is_original(text)


def _boundary(text):
    """Where an unpunctuated original gives way to Korean within one sentence, or None.

    The characters before it must be a passage, and the Korean must begin with a word of its own."""
    match = re.match(rf"^([{_HAN}\s,，、:：;；·]+)(?=\s[가-힣]{{2,}})\s", text)
    if not match or len(HAN.findall(match[1])) < 12 or not _literary(match[1]):
        return None
    first = re.match(r"[가-힣]+", text[match.end():])[0]
    # "… 등은", "… 하는": the sentence goes on; a noun or an adverb opens another one.
    if re.match(r"(?:하[는여고며면니나였였기지게]?|했|한|할|된|되|등|이[며고라나니다란었]|및|또는|과|와|의|은|는|을|를|에|로|으로|까지|부터|만|도|라|처럼|보다|같)", first):
        return None
    return match.end()


def cut(text, *, goes_on=False, tail=False):
    """[(role, text)]: role 원문, 번역문, 주석, 해설 or 본문. ``goes_on``: the paragraph began on the page before;
    ``tail``: and an original was under way there, so that its last few characters may stand here.

    The pieces joined give ``text`` again, apart from spaces where it was cut."""
    if mark := _MARK.match(text):
        return [({"original": ORIGINAL, "translation": TRANSLATION, "note": NOTE, "comment": COMMENT}[mark.lastgroup], text)]
    spans, label = [], _LABEL.match(text)
    label = 0 if goes_on or tail or not label else label.end()       # "가. 葬者…": the number stays with its passage
    for k, (a, b) in enumerate(_units(text[label:])):
        a, b = a + label, b + label
        piece = text[a:b]
        if not (goes_on and k == 0) and (at := _boundary(piece)):
            spans += [(ORIGINAL, a, a + at), ("본문", a + at, b)]
        else:
            spans.append((ORIGINAL if (is_original(piece) or tail and not k and HAN.search(piece) and not KOREAN.search(piece)) and not (goes_on and k == 0) else "본문", a, b))
    merged = []
    for role, a, b in spans:
        if merged and merged[-1][0] == role:
            merged[-1][2] = b
        else:
            merged.append([role, a, b])
    # A few characters quoted among Korean sentences stay where they are; a short maxim that opens the paragraph counts.
    for k, item in enumerate(merged):
        piece = text[item[1]:item[2]]
        if item[0] == ORIGINAL and not (tail and not k) and (
                len(HAN.findall(piece)) < (8 if k else 5) or not KOREAN.search(piece) and not _literary(piece)):
            item[0] = "본문"
    # Quoted in the middle of a Korean paragraph, an original is part of what that paragraph says.
    if merged and merged[0][0] != ORIGINAL and not goes_on and is_korean(text[merged[0][1]:merged[0][2]]):
        for item in merged:
            item[0] = "본문"
    if merged:
        merged[0][1] = 0
    out = []
    for role, a, b in merged:
        if out and out[-1][0] == role:
            out[-1][2] = b
        else:
            out.append([role, a, b])
    return [(role, text[a:b].strip()) for role, a, b in out]


def is_edition(texts):
    """The paragraphs of a book: are its passages given in classical Chinese and then in Korean?"""
    pairs = korean = letters = count = 0
    before = None
    for text in texts:
        count += 1
        letters += len(HAN.findall(text)) + len(KOREAN.findall(text))
        korean += len(KOREAN.findall(text))
        for role, piece in cut(text):
            if role in (ORIGINAL, TRANSLATION, "본문") and (role != "본문" or is_korean(piece)):
                pairs += before == ORIGINAL and role != ORIGINAL
                before = role
            elif len(piece) > 40:
                before = None
    return pairs >= max(3, count / 60) and korean >= 0.15 * letters


def set_apart(styles, rows, *, before=None):
    """The rows of one page with original, translation and commentary in styles of their own.

    ``before``: role of the last paragraph of the page before. Rows whose text is not plain are left alone."""
    out, original, translated = [], 0, 0
    for row in rows:
        role, pieces = row.get("_role"), row.get("pieces") or ()
        if role not in BODY or len(pieces) != 1 or pieces[0]["id"] or row.get("_leader") or "\t" in pieces[0]["text"]:
            out.append(row)
            before, original = role, 0
            continue
        goes_on = bool(row.get("_joins") or role == "계속")
        parts = cut(pieces[0]["text"], goes_on=goes_on and before != ORIGINAL, tail=goes_on and before == ORIGINAL)
        for k, (kind, text) in enumerate(parts):
            if role == "계속" and not k and kind != ORIGINAL and before != ORIGINAL:
                kind = role                                # joined to the page before as it is
            elif kind == "본문":
                # A translation runs to some three times the characters of its original: a second paragraph may belong to it.
                unfinished = before == TRANSLATION and translated < 1.8 * original
                kind = TRANSLATION if before == ORIGINAL or unfinished or goes_on and k == 0 and before == TRANSLATION else role if not k else "본문"
            if kind == ORIGINAL:
                original, translated = len(HAN.findall(text)) + (original if before == ORIGINAL else 0), 0
            elif kind == TRANSLATION:
                translated += len(KOREAN.findall(text)) + len(HAN.findall(text))
            new = dict(row, pieces=[dict(pieces[0], text=text)], _role=kind, style=row["style"] if kind == role else styles.get(kind))
            if kind != role or len(parts) > 1:
                new.pop("_bold", None)
            if role == "계속" and not k:
                new["_goes_on"] = True                     # still what the page before left unfinished
            if k:
                new.update(page_break="flow", _joins=False)
            out.append(new)
            before = before if kind == "계속" else kind
    return out
