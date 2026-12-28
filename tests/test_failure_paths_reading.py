"""Things that go wrong while a book is read: a page with little ink, one bad answer or box, a review stopped
half-way, a person taking back the AI's text, a CLI that leaves something running."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import test_local_first as local_first_tests
from yeone_ocr import cli
from yeone_ocr.comparison import ComparisonProject

_Base = local_first_tests.LocalFirstTests


class Reading(_Base):
    """The page helpers of the local-first tests, without their tests."""
    def undo_ai_text(self):
        project = ComparisonProject.load(self.record()["local_first"]["project_path"])
        project.undo_edit(1)
        project.save()
        return project.text(1)

    def read_with_ai(self, engine, ai, printed):
        self.level, self.recognized_text = "precise", engine
        looks = [{"id": 1, "seen": printed, "printed": printed, "clear": True}]
        self.assertEqual(self._double([ai, ai], [looks, looks])[0], 0)

    def test_ai_text_a_person_took_back_stays_out_of_the_document(self):
        self.read_with_ai("天地咸黃宇宙洪荒", "天地咸黃宇宙洪流", "流")
        self.assertEqual(self._body(self._output(self.record())), "天地咸黃宇宙洪流")
        self.assertEqual(self.undo_ai_text(), "天地咸黃宇宙洪荒")
        self.assertEqual(self._body(self._output(self.record())), "天地咸黃宇宙洪荒")
        self._double([], [])                                             # the next run does not put it back either
        self.assertEqual(self._body(self._output(self.record())), "天地咸黃宇宙洪荒")

    def test_a_corrected_page_is_recorded_as_the_person_left_it(self):
        self.read_with_ai("天地咸黃宇宙洪荒", "天地咸黃宇宙洪流", "流")
        project = ComparisonProject.load(self.record()["local_first"]["project_path"])
        project.set_text(1, "天地咸黃宇宙洪慌"); project.save()
        self._double([], [])
        self.assertEqual(self._body(self.record()), "天地咸黃宇宙洪慌")

    def test_an_answer_of_the_wrong_shape_leaves_only_its_places_open(self):
        self.level, self.recognized_text = "precise", "天地咸黃宇宙洪荒"
        self.assertEqual(self._double(["天地威黃宇宙洪荒"] * 2, [["咸"], ["咸"]], "--no-local-ai-review")[0], 0)
        self.assertIsNotNone(self.record())

    def test_an_empty_answer_is_not_kept_for_a_page_with_print(self):
        self.level, self.recognized_text = "precise", "天地咸黃宇宙洪荒"
        self._double(["", ""])
        self.assertEqual(len(self._double(["天地咸黃宇宙洪荒"] * 3)[1]), 2)
        self.assertEqual(self._body(self.record()), "天地咸黃宇宙洪荒")

    def test_a_page_the_ai_twice_finds_empty_is_not_asked_every_run(self):
        self.level, self.recognized_text = "precise", "天地咸黃宇宙洪荒"
        runs = [self._double([""] * 4) for _ in range(4)]
        self.assertEqual([len(asked) for _rc, asked in runs], [2, 2, 0, 0])
        self.assertEqual(runs[-1][0], 0)
        self.assertEqual(self._body(self.record()), "")

    def test_a_picture_the_engine_made_strokes_of_is_done_in_the_first_run(self):
        for level in ("precise", "economy"):
            self.level, self.recognized_text, self.confidence = level, "一二丿乀卜人口", 30
            self.assertEqual([(rc, len(asked)) for rc, asked in (self._double([""] * 4) for _ in range(2))][0][0], 0)
            self.assertEqual(self._body(self.record()), "")
            self.assertEqual(self.record()["local_first"]["review"]["status"], "reviewed")

    def test_taking_back_one_automatic_edit_keeps_the_rest_of_the_ai_text(self):
        from yeone_ocr.local_first import _person_text
        page = {"corrected_text": None, "edits": [{"kind": "replace", "actor": "auto", "reason": "vote"}, {"kind": "undo"}]}
        self.assertFalse(_person_text(page))
        page["edits"][0]["reason"] = "ai-page"
        self.assertTrue(_person_text(page))

    def test_a_page_read_before_is_never_replaced_by_a_blank_record(self):
        args = lambda: self.args("--ocr-strategy", "local-fast-review", "--local-resume", "all")
        with patch("yeone_ocr.local_options.is_blank", return_value=False):   # the drawn test page has almost no ink
            cli.cmd_run(args())
        before = self._body(self.record())
        self.assertTrue(before)
        with patch("yeone_ocr.local_options.is_blank", return_value=True):
            cli.cmd_run(args())
        self.assertEqual(self._body(self.record()), before)

    def test_half_a_character_does_not_lose_the_answer(self):
        self.level, self.recognized_text = "precise", "天地咸黃宇宙洪荒"
        self.assertEqual(self._double(["天地咸黃宇宙洪\ud842"] * 2)[0], 0)
        self.assertTrue(self.record()["local_first"]["ai_page"]["used"])

    def test_a_stopped_review_is_taken_up_by_the_next_quick_run(self):
        import pymupdf
        self.confidence, self.source = 20, self.root / "book.pdf"
        with pymupdf.open() as document:
            for _ in range(3):
                document.new_page(width=96, height=48).draw_rect((5, 5, 60, 30), fill=(0, 0, 0))
            document.save(self.source)
        self.transport_callback = cli.CANCEL.set
        args = lambda: self.args("--ocr-strategy", "local-fast-review")
        self.assertEqual(cli.cmd_run(args()), 130)
        cli.CANCEL.clear(); self.transport_callback = None
        self.assertEqual(cli.cmd_run(args()), 0)
        self.assertEqual({self.record(n)["local_first"]["review"]["status"] for n in (1, 2, 3)}, {"reviewed"})


for _name in [name for name in dir(_Base) if name.startswith("test_")]:
    setattr(Reading, _name, None)                                        # they run in their own module
del _Base

class Parts(unittest.TestCase):
    def test_a_line_break_inside_a_difference_stays(self):
        from yeone_ocr.ai_page import merge
        base = "天地玄黃宇宙洪荒\n日月盈昃辰宿列張"
        self.assertEqual(merge(base, "天地玄黃宇宙洪流\n目月盈昃辰宿列張")[0], "天地玄黃宇宙洪流\n目月盈昃辰宿列張")
        self.assertEqual(merge(base, "天地玄黃宇宙洪\n月盈昃辰宿列張")[0], "天地玄黃宇宙洪\n月盈昃辰宿列張")

    def test_little_or_pale_print_is_not_a_blank_page(self):
        from yeone_ocr.local_options import is_blank
        page = Image.new("L", (2480, 3508), 255)
        self.assertTrue(is_blank(page))
        ImageDraw.Draw(page).rectangle((10, 10, 16, 16), fill=0)          # a speck
        self.assertTrue(is_blank(page))
        ImageDraw.Draw(page).rectangle((1000, 1000, 1040, 1006), fill=0)  # one small character: 一
        self.assertFalse(is_blank(page))
        pale = Image.new("L", (2480, 3508), 250)
        ImageDraw.Draw(pale).rectangle((300, 300, 1500, 400), fill=175)
        self.assertFalse(is_blank(pale))
        self.assertFalse(is_blank(Image.new("L", (100, 100), 10)))
        low = Image.new("L", (2480, 3508), 150)                           # dark print on a gray plate
        ImageDraw.Draw(low).rectangle((300, 300, 1500, 400), fill=125)
        self.assertFalse(is_blank(low))

    def test_a_scanned_blank_page_is_blank(self):
        from PIL import ImageChops, ImageFilter
        from yeone_ocr.local_options import is_blank
        page = Image.new("L", (1749, 2481), 245)
        noise = Image.effect_noise(page.size, 10)
        self.assertTrue(is_blank(ImageChops.add(page, noise, 1, -128)))
        ImageDraw.Draw(page).rectangle((0, 0, 25, 2481), fill=190)        # a shadow at the edge
        for y in range(300, 2000, 60):
            for x in range(300, 1400, 60):
                ImageDraw.Draw(page).rectangle((x, y, x + 30, y + 5), fill=200)   # the back of the leaf showing through
        self.assertTrue(is_blank(page.filter(ImageFilter.GaussianBlur(1))))

    def test_a_box_over_the_edge_does_not_cost_the_page_its_text(self):
        from ab_ocr.local_engines import parse_worker_result
        from ab_ocr.ocr import OCRError
        word = lambda *box: {"text": "字", "bbox": list(box), "confidence": None, "block": 1, "paragraph": 1, "line": 1}
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "r.json"

            def parse(engine, *words):
                path.write_text(json.dumps({"text": "字字字", "words": words, "engine_version": "1",
                                            "engine_metadata": {"generation_complete": True}}), encoding="utf-8")
                return parse_worker_result(path, 100, 50, engine=engine)
            got = parse("surya", word(-3, 0, 40, 60), word(50, 10, 50, 20), word(1, 1, 9, 9))
            self.assertEqual((got["text"], [w["bbox"] for w in got["words"]]), ("字字字", [[0, 0, 40, 50], [1, 1, 9, 9]]))
            self.assertEqual(got["engine_metadata"]["boxes_fitted"], {"cut": 1, "dropped": 1})
            with self.assertRaises(OCRError):
                parse("easyocr", word(-3, 0, 40, 60))                    # a detector's box is a measurement

    def test_a_phone_photo_is_one_page(self):
        from ab_ocr.ocr import document_info
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "photo.jpg"
            Image.new("RGB", (400, 300), "white").save(path, "MPO", save_all=True, append_images=[Image.new("RGB", (100, 75), "gray")])
            self.assertEqual(document_info(path)["page_count"], 1)

    def test_a_reset_that_just_passed_is_not_tomorrow(self):
        import datetime
        from yeone_ocr.claude_subscription import reset_after
        self.assertEqual(reset_after("limit resets 3pm", datetime.datetime(2026, 12, 23, 15, 1)), 60.0)
        self.assertGreater(reset_after("limit resets 3pm", datetime.datetime(2026, 12, 23, 15, 30)), 80000)


class Gpu(unittest.TestCase):
    def run_pages(self, started, outcomes):
        from ab_ocr import local_engines, ocr
        from yeone_ocr.engine_pool import EnginePool
        answers = iter(outcomes)

        class Session:
            def __init__(self, *_a, **_k): self.started, self.cleanup_failures = False, []
            def __enter__(self): return self
            def __exit__(self, *_a): pass
            close = __exit__
            def recognize_file(self, *_a, **_k):
                self.started = started
                answer = next(answers)
                if answer is None:
                    raise ocr.OCRError("오류")
                return answer
        got = []
        with patch.object(local_engines, "RecognitionSession", Session), EnginePool() as pool:
            for _ in outcomes:
                try:
                    got.append(pool.recognize("a.pdf", engine="surya", languages="kor+chi_tra", engine_root="."))
                except ocr.OCRError:
                    got.append(None)
            return got, pool.failed_gpu_engines()

    def test_one_bad_page_does_not_take_the_engine_from_the_book(self):
        self.assertEqual(self.run_pages(True, [None, "둘", "셋"]), ([None, "둘", "셋"], ()))
        self.assertEqual(self.run_pages(True, [None, None, "셋"]), ([None, None, None], ("surya",)))

    def test_an_engine_without_a_worker_is_left_out_at_once(self):
        self.assertEqual(self.run_pages(False, [None, "둘"]), ([None, None], ("surya",)))


class Plans(unittest.TestCase):
    def test_a_child_that_keeps_the_output_open_does_not_hold_the_run(self):
        from yeone_ocr.comparison_ai import AIReviewCancelled
        from yeone_ocr.subscriptions import Session
        stop = threading.Event()
        session = SimpleNamespace(should_stop=stop.is_set, _lock=threading.RLock(), _procs=set())
        leaves_child = [sys.executable, "-c", "import subprocess,sys;subprocess.Popen([sys.executable,'-c','import time;time.sleep(45)'])"]
        started = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            Session._run(session, leaves_child, timeout=1.5)
        threading.Timer(1, stop.set).start()
        with self.assertRaises(Exception) as caught:
            Session._run(session, leaves_child, timeout=40)
        self.assertNotIsInstance(caught.exception, subprocess.TimeoutExpired)
        self.assertLess(time.monotonic() - started, 30)

    def test_long_input_and_output_arrive_whole(self):
        from yeone_ocr.subscriptions import Session
        session = SimpleNamespace(should_stop=lambda: False, _lock=threading.RLock(), _procs=set())
        slow = [sys.executable, "-c", "import sys,time;time.sleep(2.5);d=sys.stdin.read();sys.stdout.write(d)"]
        text = "한자漢字" * 100_000
        done = Session._run(session, slow, input=text, timeout=30, encoding="utf-8")
        self.assertEqual((done.returncode, done.stdout), (0, text))


if __name__ == "__main__":
    unittest.main()
