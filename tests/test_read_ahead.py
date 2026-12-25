"""The engines go on with the next page while a page is compared and saved, and nothing else changes."""
import threading
import time
import unittest
from unittest.mock import patch

from ab_ocr import ocr
from ab_ocr.runtime import subprocess_environment
from yeone_ocr.engine_pool import EnginePool, pages_at_once
from yeone_ocr.read_ahead import ReadAhead


class Engines:
    def __init__(self, fail=()):
        self.calls, self.fail, self.lock, self.active, self.most = [], set(fail), threading.Lock(), 0, 0

    def __call__(self, path, *, engine, page_number, **arguments):
        with self.lock:
            self.calls.append((page_number, engine, arguments.get("languages")))
            self.active += 1
            self.most = max(self.most, self.active)
        time.sleep(.01)
        with self.lock:
            self.active -= 1
        if page_number in self.fail:
            raise ocr.OCRError(f"page {page_number}")
        return page_number, engine, arguments.get("languages")


def settle(ahead):
    for _ in range(500):
        with ahead._lock:
            if not ahead._busy:
                return
        time.sleep(.01)
    raise AssertionError("still reading ahead")


class Ahead(unittest.TestCase):
    def ahead(self, engines, pages=range(1, 7), wanted=lambda n: True, **options):
        ahead = ReadAhead(engines, pages, wanted, **options)
        self.addCleanup(ahead.close)
        return ahead

    def read(self, ahead, number, engines=("surya", "tesseract"), languages="chi_tra"):
        return [ahead.recognize("book.pdf", engine=e, page_number=number, languages=languages, should_stop=lambda: False)
                for e in engines]

    def test_the_next_two_pages_are_read_once_and_handed_over_in_their_turn(self):
        engines = Engines()
        ahead = self.ahead(engines)
        self.read(ahead, 1); ahead.page_read(); settle(ahead)
        self.assertEqual({call[0] for call in engines.calls}, {1, 2, 3})
        for number in range(2, 7):
            self.assertEqual(self.read(ahead, number), [(number, e, "chi_tra") for e in ("surya", "tesseract")])
            settle(ahead)
        self.assertEqual(len(engines.calls), len(set(engines.calls)))
        self.assertEqual(len(engines.calls), 12)                         # nothing past the last page

    def test_a_request_with_other_conditions_is_read_afresh(self):
        engines = Engines()
        ahead = self.ahead(engines)
        self.read(ahead, 1); ahead.page_read(); settle(ahead)
        self.assertEqual(self.read(ahead, 2, languages="chi_sim")[0], (2, "surya", "chi_sim"))

    def test_an_error_is_the_error_of_its_own_page(self):
        ahead = self.ahead(Engines(fail=[2]))
        self.read(ahead, 1); ahead.page_read(); settle(ahead)
        with self.assertRaisesRegex(ocr.OCRError, "page 2"):
            self.read(ahead, 2)
        self.assertEqual(self.read(ahead, 3)[0][0], 3)

    def test_pages_the_run_will_not_read_are_left_alone(self):
        engines = Engines()
        ahead = self.ahead(engines, wanted=lambda n: n not in (2, 3))
        self.read(ahead, 1); ahead.page_read(); settle(ahead)
        self.assertEqual({call[0] for call in engines.calls}, {1, 4, 5})

    def test_engines_in_turn_stay_in_turn(self):
        engines = Engines()
        ahead = self.ahead(engines)                                      # workers = 1: too little memory for two
        for number in range(1, 5):
            self.read(ahead, number); ahead.page_read()
        settle(ahead)
        self.assertEqual(engines.most, 1)

    def test_two_engines_read_side_by_side_when_the_pc_allows_it(self):
        engines = Engines()
        ahead = self.ahead(engines)
        ahead.workers = 2
        self.read(ahead, 1); ahead.page_read(); settle(ahead)
        self.assertEqual(engines.most, 2)

    def test_tesseract_alone_reads_several_pages_side_by_side_and_each_once(self):
        engines = Engines()
        ahead = self.ahead(engines, pages=range(1, 13))
        ahead.lanes = 3
        for number in range(1, 13):
            self.assertEqual(self.read(ahead, number, engines=("tesseract",)), [(number, "tesseract", "chi_tra")])
            ahead.page_read()
            with ahead._lock:
                self.assertLessEqual(len(ahead._ready), 3 + 1 + 2)       # the depth, and a page each other lane had begun
        settle(ahead)
        self.assertEqual(sorted(call[0] for call in engines.calls), list(range(1, 13)))
        self.assertTrue(1 < engines.most <= 3)

    def test_other_engines_never_read_two_pages_at_once(self):
        engines = Engines()
        ahead = self.ahead(engines)
        ahead.lanes = 3
        for number in range(1, 7):
            self.read(ahead, number); ahead.page_read()
        settle(ahead)
        self.assertEqual(engines.most, 1)

    def test_an_error_beside_other_pages_stays_with_its_page(self):
        ahead = self.ahead(Engines(fail=[3]))
        ahead.lanes = 3
        for number in (1, 2, 4, 5):
            if number == 4:
                with self.assertRaisesRegex(ocr.OCRError, "page 3"):
                    self.read(ahead, 3, engines=("tesseract",))
            self.assertEqual(self.read(ahead, number, engines=("tesseract",))[0][0], number); ahead.page_read()

    def test_how_many_pages_fit_the_pc(self):
        self.assertEqual([pages_at_once(cpu_count=n) for n in (1, 2, 4, 8, 16)], [1, 2, 3, 5, 6])
        self.assertEqual(pages_at_once(1, cpu_count=16), 1)              # "in turn" chosen in the settings
        self.assertEqual(pages_at_once(cpu_count=16, memory={"available_commit_mb": 9000, "available_physical_mb": 700}), 1)

    def test_tesseract_beside_other_pages_uses_one_thread(self):
        seen, pool = [], EnginePool()
        pool.ahead = self.ahead(Engines())
        with patch.object(ocr, "recognize_file", lambda *a, **k: seen.append(int(subprocess_environment()["OMP_THREAD_LIMIT"]))):
            for pool.ahead.lanes in (3, 1):
                pool.recognize("book.pdf", engine="tesseract", page_number=1, languages="chi_tra")
        self.assertEqual(seen, [1, int(subprocess_environment()["OMP_THREAD_LIMIT"])])

    def test_nothing_is_begun_after_stop_or_close(self):
        engines, stop = Engines(), [False]
        ahead = self.ahead(engines, stopped=lambda: stop[0])
        stop[0] = True
        self.read(ahead, 1); ahead.page_read(); settle(ahead)
        self.assertEqual({call[0] for call in engines.calls}, {1})
        stop[0] = False
        ahead.close(); ahead.page_read()
        self.assertEqual({call[0] for call in engines.calls}, {1})

    def test_the_pool_closes_it_before_its_sessions(self):
        pool = EnginePool()
        pool.ahead = ahead = self.ahead(Engines())
        pool.close()
        self.assertTrue(ahead._closed)
        self.assertIsNone(pool.ahead)


if __name__ == "__main__":
    unittest.main()
