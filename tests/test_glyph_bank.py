"""The glyph bank is drawn once, is the bank glyph_verifier would draw, and is shared by the pages of a run."""
import hashlib
from pathlib import Path
import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

import numpy as np

from ab_ocr import glyph_bank, glyph_verifier as glyph, ocr


def font():
    for folder in (Path("C:/Windows/Fonts"), Path("/usr/share/fonts")):
        for name in ("simsun.ttc", "malgun.ttf", "NotoSerifCJK-Regular.ttc", "NotoSansCJK-Regular.ttc"):
            for path in folder.rglob(name) if folder.is_dir() else ():
                return path


@unittest.skipUnless(font(), "한자 글꼴이 없음")
class Bank(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(); self.addCleanup(folder.cleanup)
        path = font()
        self.sources = [{"path": str(path), "face_index": 0, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}]
        self.folder = Path(folder.name)
        for change in (patch.object(glyph, "CJK_RANGES", ((0x4e00, 0x4f00),)), patch.object(glyph_bank, "folder", lambda: self.folder)):
            change.start(); self.addCleanup(change.stop)
        glyph_bank.release(); self.addCleanup(glyph_bank.release)

    def test_it_is_the_same_bank_drawn_or_read_back(self):
        want = glyph.GlyphVerifier(self.sources); want._build()
        for _ in range(2):
            got = glyph_bank.SharedVerifier(self.sources); got._build()
            self.assertEqual(got.labels, want.labels)
            self.assertTrue(np.array_equal(got.matrix, want.matrix))
            glyph_bank.release()

    def test_pages_together_draw_it_once_and_a_later_run_not_at_all(self):
        with patch.object(glyph_bank, "_draw", side_effect=glyph_bank._draw) as draw:
            with ThreadPoolExecutor(4) as pool:
                banks = list(pool.map(lambda _: glyph_bank.bank(self.sources), range(4)))
            self.assertTrue(all(one[0] is banks[0][0] for one in banks))
            glyph_bank.release(); glyph_bank.bank(self.sources)
            self.assertEqual(draw.call_count, 1)

    def test_a_damaged_file_is_drawn_again(self):
        want = glyph_bank.bank(self.sources)[0]
        [kept] = self.folder.glob("*.npz")
        kept.write_bytes(kept.read_bytes()[:-2000]); glyph_bank.release()
        self.assertTrue(np.array_equal(glyph_bank.bank(self.sources)[0], want))

    def test_a_folder_that_cannot_be_written_costs_only_time(self):
        (self.folder / "file").write_text("")
        with patch.object(glyph_bank, "folder", lambda: self.folder / "file" / "x"):
            self.assertTrue(len(glyph_bank.bank(self.sources)[1]))

    def test_stop_while_drawing_leaves_it_free_for_the_next_run(self):
        def stop(): raise ocr.OCRCancelled("중지")
        with self.assertRaises(ocr.OCRCancelled):
            glyph_bank.bank(self.sources, stop)
        self.assertEqual(list(self.folder.iterdir()), [])
        self.assertTrue(len(glyph_bank.bank(self.sources)[1]))


if __name__ == "__main__":
    unittest.main()
