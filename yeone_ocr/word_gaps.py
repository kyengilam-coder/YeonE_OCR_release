"""Is there a space where a printed line of Korean ends and the next one goes on?

Print does not say: a line may stop between two words or inside one. The book itself does, on every other
line, so a small model learns the book's own spacing from the insides of its lines. It starts from what
Korean prose looks like in general (data/word_gaps.json, made by scripts/build_word_gaps.py)."""
import base64
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re
import zlib

SIZE = 1 << 16
ENOUGH = 300                 # places a book has to show before it is believed
MOST = 60000                 # places looked at, spread over the book
_HAN = re.compile(r"[㐀-鿿豈-﫿]")
_KOREAN = re.compile(r"[가-힣]")
_MARKS = ",.;:!?"
_PLACE = re.compile(r"(?=(\S)( ?)(\S))")


def _slot(text):
    return zlib.crc32(text.encode()) % SIZE


def features(before, after, counts, rule):
    """What the letters around the place look like, how often the book has these words, and what the rule would say."""
    tail, head = before[-8:].rsplit(" ", 1)[-1], after[:8].split(" ", 1)[0]
    tail, head = (_HAN.sub("漢", re.sub(r"\d", "0", s)) for s in (tail, head))
    korean = re.search(r"[가-힣]*$", tail)[0]
    last, first = re.search(r"[가-힣]{0,8}$", before[-8:])[0], re.match(r"[가-힣]{0,8}", after[:8])[0]
    seen = lambda word: min(3, counts.get(word, 0))
    a, b, both = seen(last), seen(first), seen(last + first)
    found = ["0", f"l{min(len(tail), 6)}", f"r{min(len(head), 6)}", f"L{min(len(korean), 5)}", f"A{korean}|", f"B|{head}",
             f"s{tail[-1:]}{min(len(korean), 4)}", f"e{head[:1]}{min(len(head), 4)}",
             f"R{rule}", f"R{rule}{before[-1:]}", f"R{rule}/{after[:1]}",
             f"W{a}{min(len(last), 3)}", f"V{b}{min(len(first), 3)}", f"J{both}", f"WJ{a > 0}{b > 0}{both > 0}{rule}"]
    found += [f"a{n}{tail[-n:]}" for n in (1, 2, 3, 4) if len(tail) >= n] + [f"b{n}{head[:n]}" for n in (1, 2, 3, 4) if len(head) >= n]
    found += [f"x{tail[-i:]}/{head[:j]}" for i, j in ((1, 1), (2, 1), (1, 2), (2, 2)) if len(tail) >= i and len(head) >= j]
    return [_slot(f) for f in found]


def places(lines, most=MOST):
    """(before, after, spaced) for every place inside the lines that touches Korean."""
    out = []
    for text in lines:
        for m in _PLACE.finditer(text):
            if m[1] not in _MARKS and (_KOREAN.match(m[1]) or _KOREAN.match(m[3])):
                k = m.start() + 1
                out.append((text[max(0, k - 24):k], text[k + len(m[2]):k + len(m[2]) + 24], bool(m[2])))
    return out[::len(out) // most + 1]


def fit(found, counts, rule, weights=None, rounds=2, rate=.1):
    import numpy as np
    rows = [features(a, b, counts, rule(a, b)) for a, b, _spaced in found]
    wide = max(map(len, rows))
    at, on = np.zeros((len(rows), wide), int), np.zeros((len(rows), wide))
    for k, row in enumerate(rows):
        at[k, :len(row)], on[k, :len(row)] = row, 1
    truth = np.array([float(s) for _a, _b, s in found])
    weights = np.zeros(SIZE) if weights is None else weights.copy()
    past, order, chance = np.full(SIZE, 1e-8), np.arange(len(rows)), np.random.default_rng(0)
    for _ in range(rounds):
        chance.shuffle(order)
        for start in range(0, len(order), 128):
            pick = order[start:start + 128]
            guess = 1 / (1 + np.exp(-(weights[at[pick]] * on[pick]).sum(1).clip(-30, 30)))
            slope = (guess - truth[pick])[:, None] * on[pick]
            np.add.at(past, at[pick], slope ** 2)
            np.add.at(weights, at[pick], -rate * slope / np.sqrt(past[at[pick]]))
    return weights


def pack(weights):
    import numpy as np
    step = float(abs(weights).max()) / 127
    return {"size": SIZE, "step": step, "weights": base64.b64encode(zlib.compress(np.round(weights / step).astype(np.int8).tobytes(), 9)).decode()}


@lru_cache(1)
def usual():
    """Korean prose in general."""
    import numpy as np
    saved = json.loads((Path(__file__).parent / "data" / "word_gaps.json").read_text(encoding="utf-8"))
    if saved["size"] != SIZE:
        raise ValueError("word_gaps.json")
    return np.frombuffer(zlib.decompress(base64.b64decode(saved["weights"])), np.int8) * saved["step"]


class Words(dict):
    """The words a book sets apart, with their number, and the spacing learnt from it."""

    weights = None
    digest = ""

    def learn(self, lines, rule):
        found = places(dict.fromkeys(lines))
        if len(found) >= ENOUGH:
            try:
                self.weights = fit(found, self, rule, usual())
                self.digest = hashlib.sha256(self.weights.round(6).tobytes()).hexdigest()
            except (OSError, ValueError, KeyError, zlib.error):        # the rules alone
                self.weights = None
        return self

    def spaced(self, before, after, rule):
        """True or False; None when the book has too little Korean to say."""
        if self.weights is None or not before or not after or before[-1] in _MARKS or not (
                _KOREAN.match(before[-1]) or _KOREAN.match(after[0])):
            return None
        return bool(self.weights[features(before[-24:], after[:24], self, rule)].sum() > 0)
