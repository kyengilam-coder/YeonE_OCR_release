"""The places of a whole book a person should compare with the print, one after another.

Items come from the red marks of the output records and from the book check (term_oddities). A place
kept as it is goes to quick_review.json and loses its mark in the next document; a changed one is an
ordinary correction of the comparison project, so it can be undone there."""
from __future__ import annotations

import json
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path

FILE = "quick_review.json"
AROUND = 6                      # characters on each side that identify a kept place
OFTEN = 4                       # a spelling seen this often ...
RARE = 1                        # ... against one seen this often, in the same words


# ------------------------------------------------------------------ page text of an output record
def page_lines(record) -> list[tuple[str, str]]:
    """[(region id, line)] in the engine's line order, the order the project text has."""
    from .schema import PageReading, paragraph_text
    regions = PageReading.model_validate(record["merged"]).regions
    lines = [(r.id, paragraph_text(r.paragraphs[0])) for r in regions if r.paragraphs]

    def number(item):
        tail = item[0].rsplit("-", 1)[-1]
        return int(tail) if item[0].startswith("local-line-") and tail.isdigit() else 0
    return sorted(lines, key=number) if all(number(line) for line in lines) else lines


def _key(text, start, end):
    # Without whitespace: a line broken elsewhere next time is still the same place. The number tells
    # apart the same words said again on the page.
    before, value, after = ("".join(part.split()) for part in (text[:start], text[start:end], text[end:]))
    around = before[-AROUND:] + value + after[:AROUND]
    first, at, times = len(before) - len(before[-AROUND:]), -1, 0
    compact = before + value + after
    while 0 <= (at := compact.find(around, at + 1)) < first:
        times += 1
    return "\t".join((before[-AROUND:], value, after[:AROUND], str(times)))


def _settled(text, keys):
    """([(start, end)] of the settled places found in the text, the keys not found in it)."""
    where = [i for i, c in enumerate(text) if not c.isspace()]
    compact, spans, missing = "".join(text[i] for i in where), [], []
    for key in keys:
        parts, at = key.split("\t"), -1
        if len(parts) == 4 and parts[1] and parts[3].isdigit():
            for _ in range(int(parts[3]) + 1):
                at = compact.find("".join(parts[:3]), at + 1)
                if at < 0:
                    break
        if at < 0:
            missing.append(key)
        else:
            start = at + len(parts[0])
            spans.append((where[start], where[start + len(parts[1]) - 1] + 1))
    return spans, missing


def load_kept(work_dir, *, strict=False) -> dict:
    """``strict``: before writing. A file that cannot be read must not be taken for an empty one and replaced."""
    path = Path(work_dir) / FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(n): [k for k in keys if isinstance(k, str)] for n, keys in data["kept"].items() if isinstance(keys, list)}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        if strict:
            raise ValueError(f"확인을 마친 기록을 읽지 못했습니다. 파일을 고치거나 다른 곳으로 옮긴 뒤 다시 여십시오.\n{path}") from exc
        return {}


def save_kept(work_dir, kept) -> None:
    from .state import write_atomic
    write_atomic(Path(work_dir) / FILE, json.dumps({"schema_version": 1, "kept": kept}, ensure_ascii=False, indent=1))


def _marks(record):
    """(page text, [(start, end, grade dict)]) of the red marks, positions in the page text."""
    lines = page_lines(record)
    starts, at = {}, 0
    for identifier, line in lines:
        starts[identifier] = at
        at += len(line) + 1
    text = "\n".join(line for _id, line in lines)
    marks = [(starts[g["region_id"]] + g["start"], starts[g["region_id"]] + g["end"], g)
             for g in record.get("local_grades") or ()
             if g.get("grade") == "red" and not g.get("para") and g.get("region_id") in starts]
    return text, marks


def drop_kept(records, work_dir) -> int:
    """Takes the marks a person already confirmed off the output records (in place)."""
    kept, dropped = load_kept(work_dir), 0
    for record in records if kept else ():
        keys = kept.get(str(record.get("pdf_page")), ())
        if not keys or not record.get("local_grades"):
            continue
        try:
            text, marks = _marks(record)
        except (ValueError, KeyError, TypeError):
            continue
        spans, _missing = _settled(text, keys)
        done = [g for a, b, g in marks if any(x <= a and b <= y for x, y in spans)]
        if done:
            record["local_grades"] = [g for g in record["local_grades"] if not any(g is d for d in done)]
            dropped += len(done)
    return dropped


# ------------------------------------------------------------------ book check
def _han(char):
    return unicodedata.category(char) == "Lo" and "\u3400" <= char <= "\U000323af" and not "\uac00" <= char <= "\ud7a3"


def term_oddities(texts) -> list[dict]:
    """Characters that differ from how the book writes the same words everywhere else and look like the
    usual one: [{"page", "start", "end", "usual", "times"}] with positions in the page text.

    ``texts``: {page: text}. Only pointed out, never changed: the misprint may be in the book."""
    from .ai_check import SIMILAR, _same, look_alike
    windows = ((3, 0), (2, 1), (1, 2), (0, 3))
    seen = [defaultdict(Counter) for _ in windows]
    pages = {}
    for page, text in texts.items():
        where = [i for i, c in enumerate(text) if not c.isspace()]
        compact = "".join(text[i] for i in where)
        pages[page] = where, compact
        for i, char in enumerate(compact):
            if _han(char):
                for table, (left, right) in zip(seen, windows):
                    around = compact[i - left:i] + compact[i + 1:i + 1 + right] if i >= left else ""
                    if len(around) == left + right and all(map(_han, around)):
                        table[around][char] += 1
    out = []
    for page, (where, compact) in pages.items():
        for i, char in enumerate(compact):
            if not _han(char):
                continue
            votes = Counter()
            for table, (left, right) in zip(seen, windows):
                if i < left:
                    continue
                found = table.get(compact[i - left:i] + compact[i + 1:i + 1 + right])
                if found and found[char] <= RARE and len(found) > 1:
                    usual, times = found.most_common(1)[0]
                    if times >= OFTEN and usual != char:
                        votes[usual] = max(votes[usual], times)
            if len(votes) == 1:
                usual, times = next(iter(votes.items()))
                if not _same(char, usual) and look_alike(char, usual) >= SIMILAR:
                    out.append({"page": page, "start": where[i], "end": where[i] + 1, "usual": usual, "times": times})
    return out


# ------------------------------------------------------------------ session
def _read_there(text, start, end, engine) -> str:
    """What an engine read in the place, when it agrees with the text on both sides of it; else ""."""
    import difflib
    from .ai_check import _fold
    near = 40
    left = "".join(text[:start].split())[-near:]
    value, right = "".join(text[start:end].split()), "".join(text[end:].split())[:near]
    mine, other = left + value + right, "".join(engine.split())
    if not value or not other:
        return ""
    blocks = [b for b in difflib.SequenceMatcher(None, _fold(mine), _fold(other), autojunk=False).get_matching_blocks() if b.size >= 2]
    a, z = len(left), len(left) + len(value)
    before = next((b.b + min(a, b.a + b.size) - b.a for b in reversed(blocks) if b.a < a <= b.a + b.size), None)
    after = next((b.b + z - b.a for b in blocks if b.a <= z < b.a + b.size), None)
    if before is None or after is None or not 0 < after - before <= len(value) + 6:
        return ""
    return other[before:after]


class QuickReview:
    """All open places of one finished book. No window here: gui_quick_review draws it."""

    def __init__(self, source, work_dir, *, should_stop=None):
        from .comparison import ComparisonProject
        from .local_reading import corrected_output_records
        from .state import Work
        self.source, self.work_dir = Path(source), Path(work_dir)
        records = [r for r in Work(self.source, self.work_dir).records(repair=False)
                   if r.get("merged") and (r.get("local_first") or {}).get("project_path")]
        if not records:
            raise ValueError("이 책에는 빠른 교정에 쓸 판독이 아직 없습니다. 먼저 HWPX를 만드세요.")
        path = records[0]["local_first"]["project_path"]
        self.records = {r["pdf_page"]: r for r in corrected_output_records(records, self.source, should_stop=should_stop)}
        self._load = lambda: ComparisonProject.load(path, source_path=self.source, paged=True, lazy_pages=True)
        self.project = self._load()
        self.texts, self.items = {}, []
        self.kept = load_kept(self.work_dir, strict=True)
        self.edits, self.first = Counter(), {}           # this session's edits of a page, and its text before them
        for page, record in sorted(self.records.items()):
            text, marks = _marks(record)
            self.texts[page] = text
            self.items += [{"page": page, "start": a, "end": b, "why": "mark", "options": []} for a, b, _g in marks
                           if not (text[a:b] == "\u25a1" and (a == 0 or text[a - 1] == "\n"))]     # a printed heading sign
        self._add_terms()
        for item in self.items:                          # a variation selector belongs to the character before it
            text = self.texts[item["page"]]
            while item["end"] < len(text) and (0xFE00 <= ord(text[item["end"]]) <= 0xFE0F or 0xE0100 <= ord(text[item["end"]]) <= 0xE01EF):
                item["end"] += 1
        self.settled, self.other_keys = [], {}           # settled before: not shown, but they move along
        for page, text in self.texts.items():
            spans, self.other_keys[str(page)] = _settled(text, self.kept.get(str(page), ()))
            self.settled += [{"page": page, "start": a, "end": b, "state": "kept"} for a, b in spans]
        self.items = [i for i in self.items if not any(
            s["page"] == i["page"] and s["start"] <= i["start"] and i["end"] <= s["end"] for s in self.settled)]
        self.items.sort(key=lambda i: (i["page"], i["start"]))
        for item in self.items:
            item["state"] = ""
            item["original"] = self.value(item)

    def _add_terms(self):
        at = {(i["page"], p): i for i in self.items for p in range(i["start"], i["end"])}
        for odd in term_oddities(self.texts):
            item = at.get((odd["page"], odd["start"]))
            note = f"이 책은 같은 말을 「{odd['usual']}」(으)로 {odd['times']}번 씀"
            if item is None:
                self.items.append({"page": odd["page"], "start": odd["start"], "end": odd["end"], "why": "term",
                                   "options": [odd["usual"]], "note": note})
            else:
                value = self.texts[odd["page"]][item["start"]:item["end"]]
                k = odd["start"] - item["start"]
                item["options"].append(value[:k] + odd["usual"] + value[k + 1:])
                item["note"] = note

    def _id(self, item):
        return _key(self.texts[item["page"]], item["start"], item["end"])

    def value(self, item) -> str:
        return self.texts[item["page"]][item["start"]:item["end"]]

    def context(self, item, size=24):
        text = self.texts[item["page"]]
        return (text[max(0, item["start"] - size):item["start"]].replace("\n", " "),
                text[item["end"]:item["end"] + size].replace("\n", " "))

    def options(self, item) -> list[str]:
        """Other readings of the same place: the usual spelling, then what the local engines read there."""
        value, out = item["original"], list(item["options"])
        if "engine_options" not in item:
            item["engine_options"] = found = []
            text = self.texts[item["page"]]
            for run in self.project.page(item["page"])["runs"]:
                read = _read_there(text, item["start"], item["end"], (run.get("raw") or {}).get("text") or "")
                if read:
                    found.append(read)
        for option in item["engine_options"]:
            if option not in out:
                out.append(option)
        return [o for o in dict.fromkeys(out) if o and o != value][:5]

    def keep(self, item) -> None:
        if item["state"] == "changed":
            self.restore(item)
        before, item["state"] = item["state"], "kept"
        try:
            self._save_kept(item["page"])
        except OSError:
            item["state"] = before if before == "kept" else ""
            raise

    def _save_kept(self, page):
        """The settled places of a page by what stands around them now: a neighbour may have been corrected.
        Corrected ones too: a mark on a word is not wanted any more on its characters that were right."""
        keys = [*self.other_keys.get(str(page), ()),
                *(self._id(i) for i in (*self.settled, *self.items) if i["page"] == page and i["state"])]
        kept = {**self.kept, str(page): list(dict.fromkeys(keys))}
        if kept[str(page)] != self.kept.get(str(page), []):
            save_kept(self.work_dir, kept)
        self.kept = kept

    def _write(self, item, value, state):
        page, text = item["page"], self.texts[item["page"]]
        new = text[:item["start"]] + value + text[item["end"]:]
        self.first.setdefault(page, text)
        try:
            if new == self.first[page]:                  # nothing of this session is left: leave no edit behind either
                for _ in range(self.edits[page]):
                    self.project.undo_edit(page)
                edits = 0
            else:
                edits = self.edits[page] + bool(self.project.set_text(page, new, reason="quick-review"))
            self.project.save()
        except Exception:
            self.project = self._load()                  # what could not be saved must not be saved with a later page
            raise
        self.edits[page] = edits
        shift = len(value) - (item["end"] - item["start"])
        for other in (*self.settled, *self.items):
            if other is not item and other["page"] == page and other["start"] >= item["end"]:
                other["start"] += shift
                other["end"] += shift
        item["end"] = item["start"] + len(value)
        self.texts[page] = new
        item["state"] = state
        self._save_kept(page)

    def change(self, item, value) -> None:
        value = value.strip()
        if not value or "\n" in value:
            raise ValueError("고칠 글자를 넣으세요. 글자를 지우려면 비교·교정 창을 쓰세요.")
        if value == item["original"]:
            return self.keep(item)
        if item["state"] == "kept":
            self.undo(item)
        self._write(item, value, "changed")

    def restore(self, item) -> None:
        if self.value(item) != item["original"]:
            self._write(item, item["original"], "")

    def undo(self, item) -> None:
        if item["state"] == "changed":
            self.restore(item)
        elif item["state"] == "kept":
            item["state"] = ""
            self._save_kept(item["page"])
        item["state"] = ""

    def picture(self, item, dpi=300, should_stop=None):
        """(page part around the place, box of the place inside it or None)."""
        from ab_ocr.ocr import render_page
        from .ai_check import locate
        text = self.texts[item["page"]]
        record = self.records[item["page"]]
        direction = "horizontal" if record.get("mode") == "horizontal_zh" else "vertical"
        start = sum(not c.isspace() for c in text[:item["start"]])
        place = {"start": start, "end": start + sum(not c.isspace() for c in self.value(item))}
        page = self.project.page(item["page"])
        raw = next((r["raw"] for r in page["runs"] if r["id"] == page.get("baseline_run_id")), None)
        with render_page(self.source, item["page"], dpi, should_stop=should_stop) as image:
            image = image.convert("RGB")
        # Measured along the printed lines first: an engine that read the line badly also placed it badly.
        locate([place], text, None, direction, image.size, image)
        if not place.get("box"):
            locate([place], text, raw, direction, image.size, image)
        box = place.get("box")
        if not box:
            return image, None
        # The place with the lines beside it: large enough to compare strokes, wide enough to find one's place.
        room = max(dpi // 4, round(1.2 * min(box[2] - box[0], box[3] - box[1])))
        part = (max(0, box[0] - room), max(0, box[1] - room), min(image.width, box[2] + room), min(image.height, box[3] + room))
        return image.crop(part), (box[0] - part[0], box[1] - part[1], box[2] - part[0], box[3] - part[1])
