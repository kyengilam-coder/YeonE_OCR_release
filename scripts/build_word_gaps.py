"""Make yeone_ocr/data/word_gaps.json from the Korean prose of this repository's own documents."""
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def prose():
    out = {}
    for path in sorted((*ROOT.glob("docs/*.md"), ROOT / "README.md", *ROOT.glob("yeone_ocr/*.md"))):
        for line in path.read_text(encoding="utf-8").splitlines():
            line = re.sub(r"\s+", " ", re.sub(r"`[^`]*`|https?://\S+|[*#|>_]", " ", line)).strip()
            for part in re.split(r"(?<=다\.) ", line):
                if len(re.findall("[가-힣]", part)) > 15:
                    out[part] = None
    return list(out)


def main():
    from yeone_ocr.page_structure import plain_gap, words_of
    from yeone_ocr.word_gaps import fit, pack, places
    lines = prose()
    words = words_of(lines, learn=False)
    for word in [w for w, n in words.items() if n < 2]:
        del words[word]
    weights = fit(places(lines, 150000), words, lambda a, b: plain_gap(a, b, words), rounds=3, rate=.3)
    path = ROOT / "yeone_ocr/data/word_gaps.json"
    path.write_text(json.dumps(pack(weights)) + "\n", encoding="utf-8")
    print(f"{path} · {path.stat().st_size / 1024:.0f} KB · {len(lines)}문장")


if __name__ == "__main__":
    main()
