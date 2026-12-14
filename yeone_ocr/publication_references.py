"""Conservative recovery of numbered bibliographies from the original OCR line starts."""
import re

from .automatic_output import _text
from .ai_document_edit import _normalized

NUMBER = re.compile(r"^\s*[·…:：]?\s*(\d{1,3})[.．。、]\s*(?=[^\d\s])")
SUB = re.compile(r"^[一二三四五六七八九十]+[·、．.]\S{1,24}$")
HEADING = re.compile(r"^.{0,30}(?:參考文獻|参考文献|참고문헌|참고 문헌)$")
YEAR = re.compile(r"(?:18|19|20)\d{2}")
START = r"[.．。、]\s*(?=[『《㐀-鿿豈-﫿가-힣A-Za-z])"


def bibliography(record, selected):
    """Require a serial run supported by source lines AND by the printable text.

    A record may start with the previous page's journal/folio or finish with
    a subtitle. Never infer a missing number or retype a citation from OCR.
    """
    lines = [_text(r).strip() for r in record["merged"]["regions"]
             if r.get("kind") in ("본문","제목") and _text(r).strip()]
    numbers = [int(m[1]) for t in lines if (m:=NUMBER.match(t))]
    if len(numbers)<2 or numbers != list(range(numbers[0],numbers[0]+len(numbers))):
        return
    refs = [t for t in lines if NUMBER.match(t)]
    subtitles = [t for t in lines if SUB.fullmatch(t)]
    titled = bool(lines and HEADING.fullmatch(lines[0]))
    dated = sum(len(YEAR.findall(t)) for t in lines)>=len(numbers)*.6
    books = sum(("《" in t or "『" in t) for t in refs)>=len(numbers)*.65
    publishers = all(re.search(r"[撰編编輯辑刊版]",t) for t in refs)
    if not ((dated and len(numbers)>=3) or (books and (subtitles or titled or dated or publishers))):
        return
    raw = " ".join(p.text.strip() for p in selected).strip()
    if "\t" in raw or re.search(r"(?:[·.⋯…]\s*){4,}",raw):
        return
    marks = []
    pos = 0
    for number in numbers:
        match = re.compile(rf"(?<!\d){number}{START}").search(raw,pos)
        if not match:
            return
        pos = match.end()
        marks.append((match.start(),pos))
    if any(b-a>480 for (a,_),(b,_) in zip(marks,marks[1:])) or len(raw)-marks[-1][0]>480:
        return

    from .publication_sections import APPENDIX
    result = []
    first = raw[:marks[0][0]].strip()
    # Only a short subtitle independently present in a source line is split.
    def heading(part):
        for s in subtitles:
            token = s[0]+r"[·、．.]\s*\S.{0,22}$"
            m = re.search(token,part)
            if m and _normalized(m[0])==_normalized(s):
                return part[:m.start()].rstrip(),m[0]
        return part,None

    intro, sub = heading(first)
    if titled:
        m = re.match(r"^.{0,30}?(?:參考文獻|参考文献|참고 ?문헌)",intro)
        if not m:
            return
        result.append(("장제목",m[0]))
        rest = intro[m.end():].strip()
        # Introductory sections in the text field stay editable paragraphs.
        for part in re.split(r"(?<=[.。])\s*",rest):
            if not part.strip():
                continue
            for title in subtitles:
                size = len(title)
                if len(part)>size and _normalized(part[:size])==_normalized(title):
                    result.append(("부록 소제목",part[:size]))
                    part = part[size:].strip()
                    break
            if part:
                result.append(("본문",part.strip()))
    elif intro:
        if len(intro)<=55 and APPENDIX.match(intro):
            if intro[0] in "'‘“" and lines[0]==intro[0]:
                result.append(("쪽머리",intro[0]))
                intro = intro[1:].strip()
            result.append(("부록 제목",intro))
        elif len(intro)<=130 and (numbers[0]>1 or sub):
            result.append(("쪽머리" if intro in ("…","·") and intro==lines[0] else "계속",intro))
        else:
            return
    if sub:
        result.append(("부록 소제목",sub))
    for i,(begin,after) in enumerate(marks):
        end = marks[i+1][0] if i+1<len(marks) else len(raw)
        text = raw[after:end].strip()
        extra = None
        if end==len(raw) and lines[-1]=="0" and text.endswith(" 0"):
            text, extra = text[:-2], "0"
        body,sub = heading(text)
        if not body:
            return
        result.append(("참고문헌",raw[begin:after].strip()+" "+body))
        if sub:
            result.append(("부록 소제목",sub))
        if extra:
            result.append(("쪽머리",extra))
    return result
