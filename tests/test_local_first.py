"""Local-first orchestration with actual projects/plans and fake API transport."""
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

from yeone_ocr import cli
from yeone_ocr.local_first import command, POLICY
from yeone_ocr.comparison import ComparisonProject
from yeone_ocr.state import Work


def test_fast_api_review_workers_process_checkpoints_in_parallel():
    from queue import Queue
    from threading import Event
    from yeone_ocr.local_first import _AiWorkers

    started, release = Queue(), Event()
    errors = []

    def stage(number, _time, _review, _extras, session, reader, saved):
        assert session is reader is None and saved
        started.put(number)
        assert release.wait(5)

    fake_cli = SimpleNamespace(CANCEL=Event(), log=lambda _message: None)
    worker = _AiWorkers.start(SimpleNamespace(local_ai_pages=2), None, None, None, None, fake_cli,
                              stage, lambda _, error: errors.append(error), True, api_parallel=True)
    try:
        worker.submit(1, 0, {}, {}, saved=True)
        assert started.get(timeout=5) == 1
        worker.submit(2, 0, {}, {}, saved=True)
        assert started.get(timeout=5) == 2
    finally:
        release.set()
        worker.finish()
    assert not errors


def test_aborted_workers_finish_the_page_in_flight_and_leave_queued_pages():
    from threading import Event
    from yeone_ocr.local_first import _AiWorkers

    started, release, done = Event(), Event(), []

    def stage(number, _time, _review, _extras, _session, _reader, _saved):
        started.set()
        assert release.wait(5)
        done.append(number)

    fake_cli = SimpleNamespace(CANCEL=Event(), log=lambda _message: None)
    worker = _AiWorkers.start(SimpleNamespace(local_ai_pages=1), None, None, None, None, fake_cli,
                              stage, lambda *_: None, True, api_parallel=True)
    for number in (1, 2, 3):
        worker.submit(number, 0, {}, {}, saved=True)
    assert started.wait(5)
    worker.abort()
    release.set()
    assert worker.finish() == 130
    assert done == [1]


def test_automatic_split_uses_weighted_rotation_and_skips_unavailable_account():
    from queue import Queue
    from yeone_ocr.local_first import _AiWorkers

    assigned = Queue()
    sessions = {name: SimpleNamespace(available=True, short=lambda name=name: name)
                for name in ('gemini', 'chatgpt', 'claude')}
    for session in sessions.values():
        session.ready_for_page = lambda split, session=session: session.available
        session.prepare_page = lambda split: None
    crews = [{'plan': name, 'session': session, 'reader': None, 'pages': 1}
             for name, session in sessions.items()]
    def stage(number, _started, _review, _extras, session, _reader, _saved):
        assigned.put((number, session.short()))
    def failed(_number, error):
        assigned.put(error)
    workers = _AiWorkers(crews, stage, failed, lambda _message: None)
    names = []
    try:
        for number in range(1, 10):
            if number == 7:
                sessions['chatgpt'].available = False
            workers.submit(number, 0, {}, {})
            page, name = assigned.get(timeout=5)
            assert page == number
            names.append(name)
    finally:
        workers.finish()
    assert names == ['gemini', 'chatgpt', 'claude', 'gemini', 'chatgpt', 'gemini',
                     'gemini', 'claude', 'gemini']


def test_chatgpt_returns_to_page_distribution_before_local_wait_expires(monkeypatch):
    from queue import Queue
    from threading import Event
    from yeone_ocr import chatgpt_subscription, subscriptions
    from yeone_ocr.local_first import _AiWorkers

    assigned = Queue()
    quota_checked, quota_restored, rejoined = Event(), Event(), Event()

    def read_quota(*, stop):
        available = quota_restored.is_set()
        quota_checked.set()
        return available

    def log(message):
        if "한도 회복 확인" in message:
            rejoined.set()

    monkeypatch.setattr(subscriptions, "_clock", lambda: 0.0)  # The 40-minute wait cannot expire.
    monkeypatch.setattr(subscriptions, "CHATGPT_QUOTA_INTERVAL", 0.05)
    monkeypatch.setattr(subscriptions, "status", lambda plan: {"usable": True})
    monkeypatch.setattr(chatgpt_subscription, "quota_available", read_quota)
    subscriptions.reset_exhausted()
    sessions = {plan: subscriptions.Session(plan, log=log) for plan in subscriptions.PLANS}
    sessions["chatgpt"].plan = "gemini"
    subscriptions.mark_exhausted("chatgpt", "limit", 2400, kind="limit")
    workers = _AiWorkers(
        [{"plan": plan, "session": session, "reader": None, "pages": 1} for plan, session in sessions.items()],
        lambda page, _started, _review, _extras, session, _reader, _saved: assigned.put((page, session.plan)),
        lambda _page, error: assigned.put(error), log, watch_chatgpt=True,
    )
    try:
        assert quota_checked.wait(5)
        for page, plan in enumerate(("claude", "gemini"), 1):
            workers.submit(page, 0, {}, {})
            assert assigned.get(timeout=5) == (page, plan)
        assert subscriptions.resting()[0]["minutes"] == 40
        assert not rejoined.is_set()
        quota_restored.set()
        assert rejoined.wait(5)
        assert "chatgpt" not in subscriptions.exhausted()
        for page, plan in enumerate(("claude", "chatgpt"), 3):
            workers.submit(page, 0, {}, {})
            assert assigned.get(timeout=5) == (page, plan)
        assert sessions["chatgpt"].plan == "chatgpt"
    finally:
        workers.finish()
        subscriptions.reset_exhausted()


class _Module:
    """A plan's module with a client of the test's own."""

    def __init__(self, module, client):
        self._module, self._client = module, client

    def __getattr__(self, name):
        return (lambda *a, **k: self._client) if name == "SubscriptionClient" else getattr(self._module, name)


class LocalFirstTests(unittest.TestCase):
    def test_intermediate_saves_of_a_page_are_not_backed_up(self):
        self.confidence = 20                                  # review call: several saves of the same page
        self.assertEqual(command(self.args("--local-ai-page", "off")), 0)
        self.assertEqual(list(self.work.rglob("prev/*.json")), [])
        self.assertEqual(command(self.args("--local-ai-page", "off")), 0)
        self.assertEqual(list(self.work.rglob("prev/*.json")), [])   # finished page: skipped, nothing copied

    def test_rewritten_record_is_backed_up_once_per_run(self):
        self.assertEqual(command(self.args("--local-ai-page", "off")), 0)
        work = Work(str(self.source), str(self.work), initialize=False)
        record = work.load_record(1)
        record["local_first"]["resume_key"] = "earlier-conditions"   # the page is processed again
        work.save_record(1, record)
        self.confidence = 20                                  # with a review call: several saves this run
        self.assertEqual(command(self.args("--local-ai-page", "off")), 0)
        copies = list(self.work.rglob("prev/*.json"))
        self.assertEqual(len(copies), 1)                     # only the record found before this run
        self.assertEqual(json.loads(copies[0].read_text(encoding="utf-8"))["local_first"]["resume_key"],
                         "earlier-conditions")

    def test_a_page_finished_with_review_off_is_not_processed_again(self):
        self.confidence = 20                                       # a page the review would have to check
        self.assertEqual(command(self.args("--no-local-ai-review", "--local-ai-page", "off")), 0)
        first = self.record()
        self.assertEqual(first["local_first"]["review"]["status"], "pending")
        with patch.object(Work, "save_record") as save:
            self.assertEqual(command(self.args("--no-local-ai-review", "--local-ai-page", "off")), 0)
            save.assert_not_called()                               # same conditions: nothing to redo
        saves = []
        original = Work.save_record
        with patch.object(Work, "save_record", lambda work, page, record: (saves.append(page), original(work, page, record))):
            self.assertEqual(command(self.args("--local-ai-page", "off")), 0)   # review on: a new condition
        self.assertTrue(saves)

    def test_page_status_not_overwritten_by_individual_proposal_review(self):
        from yeone_ocr.local_first import _record
        import time
        self.assertEqual(command(self.args()), 0)
        rec = self.record()
        project = ComparisonProject.load(rec['local_first']['project_path'])
        project.page(1)['ai_reviews'].append({'id': 'individual', 'status': 'completed',
                                            'request': {'snapshot_text': self.recognized_text}})
        overall = {'status': 'needs-local-review', 'pending_proposals': 1}
        with patch.object(project, 'ai_proposals', return_value=[{'review_id': 'individual', 'start': 0, 'end': 1}]), \
                patch('yeone_ocr.local_first._review_summary', return_value=([], [])), \
                patch('yeone_ocr.local_first._local_grades', return_value=[]):
            result = _record(project, 1, self.args(), Work(str(self.source), str(self.work), initialize=False),
                             time.perf_counter(), overall,
                             extras={'ai_page': {'text': self.recognized_text, 'mode': 'prefer'}})
        self.assertTrue(result['local_first']['ai_page']['used'])
        self.assertEqual(result['local_first']['review'], overall)

    def test_legacy_overwritten_status_replans_once_without_resending_completed_calls(self):
        self.confidence = 20
        self.assertEqual(command(self.args()), 0)
        rec = self.record()
        project = ComparisonProject.load(rec['local_first']['project_path'])
        rec['local_first']['review'] = project.page(1)['ai_reviews'][0]
        work = Work(str(self.source), str(self.work), initialize=False)
        work.save_record(1, rec)
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(len(self.calls), 1)
        repaired = self.record()
        self.assertNotEqual(repaired['local_first']['review']['status'], 'completed')
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(self.record(), repaired)
        self.assertEqual(len(self.calls), 1)

    def test_human_review_resume_preserves_record_and_skips_ai_planning(self):
        self.assertEqual(command(self.args()), 0)
        work = Work(str(self.source), str(self.work), initialize=False)
        old = self.record()
        old['local_first']['review'].update(status='needs-local-review', pending_proposals=2,
                                           unlocalized_targets=1)
        work.save_record(1, old)
        events = []
        with patch('yeone_ocr.comparison_ai.prepare_plan', side_effect=AssertionError('must not replan')), \
                patch.object(cli, 'PAGE_EVENT', lambda n, state: events.append((n, state))):
            self.assertEqual(command(self.args()), 4)
        self.assertEqual(self.record(), old)
        self.assertEqual(self.calls, [])
        self.assertEqual(events[-1], (1, 'review_pending'))
        self.assertNotIn((1, 'ai-review'), events)
        with patch('yeone_ocr.comparison_ai.prepare_plan', side_effect=AssertionError('human review is not an AI job')):
            self.assertEqual(command(self.args('--local-review-only')), 4)
        self.assertEqual(self.record(), old)

    def test_human_review_all_mode_explicitly_rechecks(self):
        self.assertEqual(command(self.args()), 0)
        work = Work(str(self.source), str(self.work), initialize=False)
        old = self.record()
        old['local_first']['review'].update(status='needs-local-review', pending_proposals=2)
        work.save_record(1, old)
        from yeone_ocr.comparison_ai import prepare_plan
        with patch('yeone_ocr.comparison_ai.prepare_plan', wraps=prepare_plan) as plan:
            self.assertEqual(command(self.args('--local-resume', 'all')), 0)
        plan.assert_called_once()

    def test_human_review_classifier_excludes_unfinished_requests(self):
        from yeone_ocr.local_first import _human_review_only
        for status in ('pending', 'failed', 'cancelled', 'reviewing'):
            self.assertFalse(_human_review_only({'status': status}))
        for extra in ({'engine_errors': {'glmocr': 'failed'}}, {'deferred_calls': 1},
                      {'outcome': {'failed': 1}}, {'outcome': {'cancelled': True}}):
            self.assertFalse(_human_review_only({'status': 'needs-local-review', **extra}))

    def test_subscription_default_continues_past_old_thousand_call_limit(self):
        from yeone_ocr.local_first import _settings, _review_allowance
        args = self.args('--local-ai-auth', 'subscription')
        self.assertEqual(args.local_ai_subscription_calls, 0)
        settings = _settings(args, args.local_ai_subscription_calls)
        for used in (999, 1000, 1439, 10000):
            with self.subTest(used=used):
                self.assertEqual(_review_allowance(150, settings, 0, used, 80), 100)
        self.assertEqual(_review_allowance(20, settings, 1000, 995, 3), 2)
        self.assertEqual(_review_allowance(20, settings, 1000, 997, 3), 0)

    def test_invalid_subscription_limit_stops_before_ocr(self):
        self.assertEqual(command(self.args('--local-ai-auth', 'subscription',
                                           '--local-ai-subscription-calls', '-1')), 2)
        self.assertEqual(self.local_calls, [])

    def test_subscription_explicit_cap_then_unlimited_resume_preserves_completed_calls(self):
        import pymupdf
        from yeone_ocr import claude_subscription
        self.source = self.root / 'subscription-two.pdf'
        with pymupdf.open() as doc:
            doc.new_page(width=96, height=48)
            doc.new_page(width=96, height=48)
            doc.save(self.source)
        self.confidence = 20
        seen = []

        class FakeCLI:
            subscription = True

            def request(self, *, model_name, system, prompt, images, schema):
                data = json.loads(prompt.split('Source DATA (JSON):\n')[1].split('\nReturn JSON')[0])
                seen.append(model_name)
                return json.dumps({'items': [{'target_id': t['id'], 'uncertain': False,
                                             'note': 'ok', 'proposals': []} for t in data['targets']]}), True, 'end_turn', {}, model_name

        args = ('--local-ai-auth', 'subscription', '--local-ai-page', 'off', '--local-ai-detail-tile', '0')
        with patch.object(claude_subscription, 'SubscriptionClient', return_value=FakeCLI()), \
                patch.object(claude_subscription, 'status', return_value={'usable': True, 'plan': 'max', 'reason': None}):
            self.assertEqual(command(self.args(*args, '--local-ai-subscription-calls', '1')), 4)
            self.assertEqual(len(seen), 1)
            # Pages are read side by side: either one may take the only call, and the other says why it waits.
            waiting = [n for n in (1, 2) if '상한 1회' in self.record(n)['local_first']['review'].get('reason', '')]
            self.assertEqual(len(waiting), 1)
            done = 3 - waiting[0]
            first = self.record(done)
            self.assertEqual(command(self.args(*args)), 0)
            self.assertEqual(len(seen), 2)
            self.assertEqual(self.record(done), first)
            self.assertEqual(command(self.args(*args)), 0)
            self.assertEqual(len(seen), 2)

    def test_memory_pressure_stops_before_new_ocr_or_ai(self):
        with patch('yeone_ocr.automatic_ocr.memory_status', return_value={'available_commit_mb': 512, 'available_physical_mb': 2048}):
            self.assertEqual(command(self.args()), 130)
        self.assertEqual(self.local_calls, [])
        self.assertEqual(self.calls, [])

    def test_storage_diagnostic_survives_recovery_failure(self):
        from yeone_ocr.local_first import _preserve_storage_failure
        from yeone_ocr.comparison_storage import storage_failure
        project = SimpleNamespace(project_path=self.root / 'project.json',
                                  save_recovery=lambda p: (_ for _ in ()).throw(OSError('recovery unavailable')))
        with patch.dict(os.environ, {'LOCALAPPDATA': str(self.root / 'local')}):
            _preserve_storage_failure(SimpleNamespace(dir=self.work), project,
                                      storage_failure(project.project_path, OSError('save failed')), lambda m: None)
        detail = next((self.work / 'storage-diagnostics').glob('*.json'))
        data = json.loads(detail.read_text('utf8'))
        self.assertTrue(data['stopped_new_requests'])
        self.assertEqual(data['recovery_error_type'], 'OSError')
        self.assertIn('recovery unavailable', data['recovery_error'])

    def test_storage_failure_stops_before_next_page_or_ai_and_saves_recovery(self):
        import fitz
        from yeone_ocr import comparison_storage as storage
        self.source = self.root / 'two-pages.pdf'
        with fitz.open() as doc:
            doc.new_page(width=400, height=200)
            doc.new_page(width=400, height=200)
            doc.save(self.source)
        original = ComparisonProject.save
        def fail_after_recognition(project, *args, **kwargs):
            if self.local_calls:
                raise storage.storage_failure(project.project_path, OSError('disk full'))
            return original(project, *args, **kwargs)
        with patch.object(ComparisonProject, 'save', fail_after_recognition):
            self.assertEqual(command(self.args()), 3)
        self.assertEqual(self.local_calls, [1])
        self.assertEqual(self.calls, [])
        files = list((self.work / 'storage-diagnostics').glob('*.recovery.yeone-compare.json'))
        self.assertEqual(len(files), 1)
        recovery = ComparisonProject.load(files[0])
        self.assertEqual(recovery.page(1)['runs'][0]['raw']['text'], self.recognized_text)

    def test_unreadable_project_stops_before_recognition_and_records_sqlite_code(self):
        import sqlite3
        from yeone_ocr import comparison_storage as storage
        error = sqlite3.DatabaseError('malformed')
        error.sqlite_errorname = 'SQLITE_CORRUPT'
        with patch('yeone_ocr.local_first._project', side_effect=storage.storage_failure('missing.sqlite', error)):
            self.assertEqual(command(self.args()), 3)
        self.assertEqual(self.local_calls, [])
        self.assertEqual(self.calls, [])
        report = next((self.work / 'storage-diagnostics').glob('*.json'))
        self.assertEqual(json.loads(report.read_text(encoding='utf-8'))['detail']['sqlite_errorname'], 'SQLITE_CORRUPT')

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.source = self.root / "source.png"
        Image.new("RGB", (400, 200), "white").save(self.source)
        self.work = self.root / "work"
        self.confidence = 99
        self.omit_geometry = False
        self.calls = []
        self.local_calls = []
        self.api_failure = False
        self.transport_callback = None
        self.recognized_text = "天地玄黃"
        cli.CANCEL.clear()
        self.addCleanup(cli.CANCEL.clear)
        self.env = patch.dict(os.environ, {"OPENAI_API_KEY": "synthetic-test-key"})
        self.env.start()
        self.addCleanup(self.env.stop)
        for name in ("make_textlayer", "cmd_build", "cmd_review", "cmd_report"):
            mock = patch.object(cli, name, return_value=0)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        p = patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=self.recognize)
        p.start()
        self.addCleanup(p.stop)
        p = patch("yeone_ocr.comparison_ai.create_client", side_effect=self.client)
        p.start()
        self.addCleanup(p.stop)

    def args(self, *extra):
        return cli.build_parser().parse_args(["run", str(self.source), "--work", str(self.work),
            "--reader", "openai", "--model", "synthetic-vision", "--mode", "horizontal_zh",
            "--pdf-only", *extra])

    def recognize(self, project, number, **kwargs):
        self.local_calls.append(number)
        # Reuse completed readings just as the actual engine wrapper does (reported as skipped).
        added = not project.page(number)["runs"]
        if added:
            raw = {"kind": "recognition", "schema_version": 1, "engine": "ppocrv6",
                "coordinate_system": "rendered-image pixels, xyxy", "text": self.recognized_text,
                "words": ([{"text": self.recognized_text, "bbox": [40, 20, 160, 70], "confidence": self.confidence,
                           "block": 1, "paragraph": 1, "line": 1}] if self.recognized_text and not self.omit_geometry else []),
                "source_path": str(project.source_path), "source_sha256": project.source_sha256,
                "page_number": number, "image_width": 400, "image_height": 200,
                "engine_version": "synthetic", "languages": "chi_tra", "psm": None,
                "duration_seconds": 0, "preprocessing": {}, "engine_metadata": {}}
            project.add_result(raw, request={"profile": "traditional", "direction": "horizontal", "dpi": 300,
                                             "engine_root": None, "policy": "local-three-engine-v1"})
            project.choose_baseline(number, "ppocrv6", automatic=True)
        kwargs["on_result"](None)
        return {"cancelled": False, "completed": ["ppocrv6"] if added else [], "skipped": [] if added else ["ppocrv6"],
                "selection": {"selected_engine": "ppocrv6"}}

    def client(self, *_args, **_kwargs):
        def create(**kwargs):
            self.calls.append(kwargs)
            if self.api_failure:
                raise OSError("synthetic network failure")
            data = json.loads(kwargs["input"][0]["content"][0]["text"].split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
            result = {"items": [{"target_id": t["id"], "uncertain": False, "note": "verified synthetic",
                "proposals": []} for t in data["targets"]]}
            if self.transport_callback is not None:
                self.transport_callback()
            return SimpleNamespace(output_text=json.dumps(result), status="completed", model="synthetic-vision", id="test",
                                   usage=SimpleNamespace(input_tokens=12, output_tokens=8))
        return SimpleNamespace(responses=SimpleNamespace(create=create), close=lambda: None)

    def record(self, number=1):
        return Work(str(self.source), str(self.work), initialize=False).load_record(number)

    def test_default_run_routes_local_first_and_clean_v6_uses_zero_api(self):
        args = self.args()
        self.assertEqual(args.ocr_strategy, "local-first")
        with patch.object(cli, "cmd_read", side_effect=AssertionError("full-page AI forbidden")):
            self.assertEqual(cli.cmd_run(args), 0)
        self.assertEqual(self.calls, [])
        rec = self.record()
        self.assertEqual(rec["pipeline"], POLICY)
        self.assertEqual(rec["image_frame"], "full-page")
        self.assertEqual(rec["local_first"]["review"]["status"], "no-api-needed")
        self.make_textlayer.assert_called_once()

    def test_low_confidence_single_v6_review_crops_and_resume_skips_paid_call(self):
        self.confidence = 20
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(len(self.calls), 1)
        rec = self.record()
        self.assertEqual(rec["local_first"]["review"]["status"], "reviewed")
        project = ComparisonProject.load(rec["local_first"]["project_path"])
        image = project.page(1)["ai_reviews"][0]["request"]["images"][0]
        self.assertNotEqual(image["source_bbox"], [0, 0, 400, 200])
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(ComparisonProject.load(project.project_path).page(1)["runs"][0]["raw"]["text"], "天地玄黃")

    def seed_ledger(self, read="地", actual="池"):
        from yeone_ocr import confusion_memory as memory
        store = memory.store_path()
        store.write_text(json.dumps({"format": memory.FORMAT, "version": memory.VERSION, "enabled": True, "suppressed": [],
            "documents": {"e" * 32: {"at": "2026-11-01T00:00:00+0000", "source": "other.pdf", "pages": 3,
                "engines": {"ppocrv6": {"versions": [], "coverage_basis": memory.COVERAGE_BASIS, "seen": {read: 10},
                                        "pairs": [[read, actual, {"human": 3}, []]]}}}}}), encoding="utf-8")
        return memory

    def test_review_only_preserves_reading_and_does_not_reread_or_build(self):
        self.confidence = 20
        self.api_failure = True
        command(self.args())
        before = self.record()
        project = ComparisonProject.load(before['local_first']['project_path'])
        raw_before = project.page(1)['runs']
        self.api_failure = False
        local_before = list(self.local_calls)
        self.make_textlayer.reset_mock()
        with patch('yeone_ocr.local_first._ai_page_reader', side_effect=AssertionError('no page reread')):
            self.assertEqual(command(self.args('--local-review-only')), 0)
        after = self.record()
        for key in before:
            if key not in {'local_first', 'usage'}:
                self.assertEqual(before[key], after[key], key)
        self.assertEqual(self.local_calls, local_before)
        self.make_textlayer.assert_not_called()
        project = ComparisonProject.load(before['local_first']['project_path'])
        self.assertEqual(project.page(1)['runs'], raw_before)
        self.assertEqual(len(project.page(1)['ai_reviews']), 2)
        calls = len(self.calls)
        self.assertEqual(command(self.args('--local-review-only')), 0)
        self.assertEqual(len(self.calls), calls)

    def test_learned_confusion_routes_a_confident_reading_and_the_run_joins_the_ledger(self):
        memory = self.seed_ledger()
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(len(self.calls), 1)                       # confidence 99, routed only by the ledger
        prompt = self.calls[0]["input"][0]["content"][0]["text"]
        self.assertIn("LEARNED CONFUSIONS", prompt)
        review = self.record()["local_first"]["review"]
        self.assertEqual(review["difficulty_reasons"], {"learned-confusable": 1})
        self.assertEqual(review["status"], "reviewed")
        project = ComparisonProject.load(self.record()["local_first"]["project_path"])
        self.assertEqual(project.text(1), "天地玄黃")                # the ledger never changes text
        documents = json.loads(memory.store_path().read_text(encoding="utf-8"))["documents"]
        self.assertEqual(documents[project._id]["engines"]["ppocrv6"]["seen"], {"地": 1})

    def test_learned_confusions_can_be_switched_off_for_a_run(self):
        self.seed_ledger()
        self.assertEqual(command(self.args("--no-local-learned-confusions")), 0)
        self.assertEqual(self.calls, [])

    def test_run_end_collects_glyph_samples_for_the_project(self):
        with patch("yeone_ocr.glyph_samples.collect_quietly") as collect:
            self.assertEqual(command(self.args()), 0)
        collect.assert_called_once()
        project = collect.call_args.args[0]
        self.assertEqual(project.project_path, Path(self.record()["local_first"]["project_path"]))

    def test_an_engine_failure_is_reported_and_the_page_is_not_called_checked(self):
        """Codex review (1.2.17): a failed engine left one reading and the page still ended "no API needed"."""
        original = self.recognize
        def recognize(project, number, **kwargs):
            outcome = original(project, number, **kwargs)
            outcome["errors"] = {"glmocr": "GPU 메모리 부족"}
            outcome["selection"] = {"selected_engine": "ppocrv6",
                                    "scores": [{"engine": "ppocrv6", "characters": 4, "score": 0.9}]}
            return outcome
        logs = []
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=recognize), \
                patch.object(cli, "log", side_effect=logs.append):
            self.assertEqual(command(self.args()), 4)                                     # 4: pages left to check
        review = self.record()["local_first"]["review"]
        self.assertEqual(review["status"], "needs-local-review")
        self.assertEqual(review["engine_errors"], {"glmocr": "GPU 메모리 부족"})
        self.assertTrue(any("엔진 실패" in line and "glmocr" in line for line in logs))

    def test_an_engine_failure_on_resume_is_judged_again_not_copied_from_the_last_run(self):
        """Codex re-review: a page finished earlier was reused as "no API needed" though an engine failed now."""
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(self.record()["local_first"]["review"]["status"], "no-api-needed")
        original = self.recognize
        def recognize(project, number, **kwargs):
            outcome = original(project, number, **kwargs)                       # nothing ran again: reading reused
            outcome["errors"] = {"glmocr": "GPU 메모리 부족"}
            outcome["selection"] = {"selected_engine": "ppocrv6",
                                    "scores": [{"engine": "ppocrv6", "characters": 4, "score": 0.9}]}
            return outcome
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=recognize):
            self.assertEqual(command(self.args()), 4)
        self.assertEqual(self.record()["local_first"]["review"]["status"], "needs-local-review")

    def test_an_engine_failure_with_other_readings_left_still_needs_no_extra_check(self):
        original = self.recognize
        def recognize(project, number, **kwargs):
            outcome = original(project, number, **kwargs)
            outcome["errors"] = {"glmocr": "시간 초과"}
            outcome["selection"] = {"selected_engine": "ppocrv6", "scores": [
                {"engine": "ppocrv6", "characters": 4, "score": 0.9}, {"engine": "surya", "characters": 4, "score": 0.8}]}
            return outcome
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=recognize):
            self.assertEqual(command(self.args()), 0)
        self.assertEqual(self.record()["local_first"]["review"]["status"], "no-api-needed")

    def test_record_carries_per_glyph_grades_for_document_colours(self):
        self.confidence = 20
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            command(self.args())
        self.assertEqual(self.record()["local_grades"],
                         [{"region_id": "local-line-1", "para": 0, "start": 0, "end": 4, "grade": "blue"}])

    def test_skip_blank_reads_no_engine_and_saves_an_empty_record(self):
        self.assertEqual(command(self.args("--local-skip-blank")), 0)
        self.assertEqual(self.local_calls, [])
        rec = self.record()
        self.assertEqual((rec["model"], rec["local_first"]["review"]["status"]), ("blank-page", "blank-page"))
        self.assertEqual(rec["merged"]["regions"], [])
        self.assertEqual(self.calls, [])

    def test_options_are_recorded_and_ai_batch_reaches_the_plan(self):
        self.confidence = 20
        self.assertEqual(command(self.args("--local-ai-batch", "3")), 0)
        rec = self.record()
        self.assertEqual(rec["local_first"]["options"], {"ai_batch": 3})          # columns is the default now
        project = ComparisonProject.load(rec["local_first"]["project_path"])
        self.assertEqual(project.page(1)["ai_reviews"][0]["policy"]["batch_size"], 3)

    def test_two_column_order_follows_the_switch(self):
        from yeone_ocr import local_first
        seen = []
        real = local_first._record

        def spy(project, number, args, work, started, review, extras=None):
            seen.append((extras or {}).get("columns"))
            return real(project, number, args, work, started, review, extras)
        with patch.object(local_first, "_record", side_effect=spy):
            command(self.args())
            command(self.args("--no-local-columns", "--force"))
        self.assertTrue(seen[0] is True and seen[-1] is False)
        self.assertEqual(self.record()["local_first"]["options"], {"columns": False})

    def test_easyocr_left_out_of_horizontal_pages_unless_asked(self):
        seen = []
        original = self.recognize

        def capture(project, number, **kwargs):
            seen.append(kwargs.get("exclude", ()))
            return original(project, number, **kwargs)
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=capture):
            command(self.args())
            command(self.args("--local-easyocr", "--force"))
            command(self.args("--local-exclude-engines", "tesseract", "--force"))
        self.assertEqual(seen, [("easyocr",), (), ("easyocr", "tesseract")])

    def test_kept_baseline_from_an_engine_that_did_not_run_this_time_is_used(self):
        """GLM-OCR read the page (GPU on) and an accepted correction pinned that reading; with the GPU engine
        off only PP-OCRv6 runs. The page must go on from the stored GLM-OCR reading, not stop with an error."""
        self.assertEqual(command(self.args()), 0)
        path = next((self.work / "comparison").glob("local-first-*.yeone-compare.json"))
        project = ComparisonProject.load(path, source_path=self.source)
        raw = dict(project.page(1)["runs"][0]["raw"], engine="glmocr", text="天地玄黄",
                   engine_metadata={"generation_complete": True})
        project.add_result(raw, request={"profile": "traditional", "direction": "horizontal", "dpi": 300,
                                         "engine_root": None, "policy": "local-three-engine-v1"})
        project.choose_baseline(1, "glmocr")
        project.set_text(1, "天地玄黃")
        project.save(path)
        logged = []
        with patch.object(cli, "log", side_effect=logged.append):
            rc = command(self.args("--force"))
        self.assertIn(rc, (0, 4), logged)                                     # 4: done, a page left for a person; 3 would be a failed page
        self.assertTrue(any("고정한 glmocr 판독" in line for line in logged), logged)
        self.assertFalse(any("성공한 로컬 기준 판독이 없습니다" in line for line in logged))
        self.assertEqual(ComparisonProject.load(path, source_path=self.source).page(1)["baseline_engine"], "glmocr")

    def test_missing_baseline_error_says_which_condition_failed(self):
        self.assertEqual(command(self.args()), 0)
        path = next((self.work / "comparison").glob("local-first-*.yeone-compare.json"))
        project = ComparisonProject.load(path, source_path=self.source)
        raw = dict(project.page(1)["runs"][0]["raw"], engine="glmocr", engine_metadata={"generation_complete": True})
        project.add_result(raw, request={"profile": "traditional", "direction": "horizontal", "dpi": 300,
                                         "engine_root": None, "policy": "local-three-engine-v1"})
        project.choose_baseline(1, "glmocr", automatic=True)                     # not pinned by an edit
        project.page(1)["baseline_choice"] = "automatic"
        project.save(path)
        logged = []
        with patch.object(cli, "log", side_effect=logged.append), \
                patch("yeone_ocr.automatic_ocr.run_automatic_page",
                      return_value={"cancelled": False, "completed": [], "skipped": ["ppocrv6"], "selection": {}}):
            command(self.args("--force"))
        error = next(line for line in logged if "성공한 로컬 기준 판독이 없습니다" in line)
        self.assertIn("glmocr이 이번에 돌지 않았고", error)
        self.assertIn("이번에 읽은 엔진: ppocrv6", error)

    def test_gpu_engines_follow_the_flag_then_the_environment_variable(self):
        seen = []
        original = self.recognize

        def capture(project, number, **kwargs):
            seen.append(kwargs.get("gpu_engines"))
            return original(project, number, **kwargs)
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=capture):
            with patch.dict("os.environ", {"YEONE_OCR_GPU_ENGINES": "1"}):
                command(self.args())
                command(self.args("--no-local-gpu-engines", "--force"))
            with patch.dict("os.environ", {"YEONE_OCR_GPU_ENGINES": "0"}):
                command(self.args("--force"))
                command(self.args("--local-gpu-engines", "--force"))   # 설정에서 켠 것이 환경 변수보다 앞선다
        self.assertEqual(seen, [True, False, False, True])

    def test_subscription_review_runs_through_the_signed_in_cli(self):
        from yeone_ocr import claude_subscription as subscription
        self.confidence = 20
        seen = []
        harness = self

        class FakeCLI:
            subscription = True

            def request(self, *, model_name, system, prompt, images, schema):
                data = json.loads(prompt.split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
                harness.calls.append(model_name)
                return json.dumps({"items": [{"target_id": t["id"], "uncertain": False, "note": "ok", "proposals": []}
                                             for t in data["targets"]]}), True, "end_turn", {"input_tokens": 3}, model_name

        from yeone_ocr import subscriptions
        states = []
        with patch.object(subscriptions, "ON_CHANGE", states.append), \
                patch.object(subscription, "SubscriptionClient", side_effect=lambda **_k: seen.append(1) or FakeCLI()), \
                patch.object(subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}):
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--local-ai-accept",
                                               "--local-ai-page", "off", "--local-ai-batch", "1", "--local-ai-detail-tile", "0")), 0)
        self.assertEqual(seen, [1])                                                    # one CLI client for the run
        self.assertEqual(self.record()["local_first"]["review"]["status"], "reviewed")
        self.assertEqual(self.calls, ["opus"])
        from yeone_ocr import subscriptions
        self.assertIsNone(subscriptions.active())                                     # the window's connection ends with the run
        self.assertEqual((states[0]["plan"], states[-1]), ("claude", None))
        rec = self.record()
        self.assertEqual(rec["local_first"]["review"]["ai_accept"], {"accepted": 0, "held": 0})
        self.assertEqual(rec["local_first"]["options"], {"ai_accept": True})

    def test_chatgpt_plan_reviews_through_the_codex_cli_with_its_default_model(self):
        from yeone_ocr import chatgpt_subscription, claude_subscription
        self.confidence = 20
        seen = []
        harness = self

        class FakeCodex:
            subscription = True
            transport = chatgpt_subscription.TRANSPORT

            def request(self, *, model_name, system, prompt, images, schema):
                data = json.loads(prompt.split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
                harness.calls.append(model_name)
                return json.dumps({"items": [{"target_id": t["id"], "uncertain": False, "note": "ok", "proposals": []}
                                             for t in data["targets"]]}), True, "completed", {"input_tokens": 3}, model_name

        signed_in = {"usable": True, "plan": "ChatGPT", "reason": None, "installed": True}
        with patch.object(chatgpt_subscription, "SubscriptionClient", side_effect=lambda **_k: seen.append("codex") or FakeCodex()), \
                patch.object(claude_subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}), \
                patch.object(chatgpt_subscription, "status", return_value=signed_in):
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--local-ai-plan", "chatgpt",
                                               "--local-ai-page", "off", "--local-ai-batch", "1", "--local-ai-detail-tile", "0")), 0)
        self.assertEqual(seen, ["codex"])                                              # Claude is signed in too
        self.assertEqual(self.calls, ["codex-default"])

    def test_subscription_mode_without_sign_in_keeps_the_review_pending_when_api_fallback_is_off(self):
        from yeone_ocr import claude_subscription as subscription
        self.confidence = 20
        with patch.object(subscription, "status", return_value={"usable": False, "reason": "로그인 필요"}):  # OpenAI key present
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--no-local-ai-api-fallback")), 4)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.record()["local_first"]["review"]["status"], "pending")

    def test_subscription_mode_without_sign_in_and_without_page_reading_uses_no_key(self):
        from yeone_ocr import claude_subscription as subscription
        self.confidence = 20
        with patch.object(subscription, "status", return_value={"usable": False, "reason": "로그인 필요"}):
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "off",
                                               "--no-local-ai-api-fallback")), 4)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.record()["local_first"]["review"]["status"], "pending")

    def _limited(self, seen):
        from yeone_ocr.claude_subscription import SubscriptionError

        class Limited:
            subscription = True

            def request(self, **kwargs):
                seen.append("claude")
                raise SubscriptionError("Claude 구독 사용량 한도(5시간 또는 주간)에 도달했습니다.")
        return Limited()

    def test_plan_at_its_usage_limit_hands_the_same_request_to_the_next_signed_in_plan(self):
        from yeone_ocr import chatgpt_subscription, claude_subscription
        self.confidence = 20
        seen, logs = [], []
        harness = self

        class Codex:
            subscription = True

            def request(self, *, model_name, system, prompt, images, schema):
                seen.append(model_name)
                data = json.loads(prompt.split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
                harness.calls.append(model_name)
                return json.dumps({"items": [{"target_id": t["id"], "uncertain": False, "note": "ok", "proposals": []}
                                             for t in data["targets"]]}), True, "completed", {}, model_name
        signed_in = {"usable": True, "plan": "p", "reason": None, "installed": True}
        from yeone_ocr import subscriptions
        with patch.object(subscriptions, "PLANS", ("claude", "chatgpt", "gemini")), \
                patch.object(claude_subscription, "SubscriptionClient", return_value=self._limited(seen)), \
                patch.object(chatgpt_subscription, "SubscriptionClient", return_value=Codex()), \
                patch.object(claude_subscription, "status", return_value=signed_in), \
                patch.object(chatgpt_subscription, "status", return_value=signed_in), \
                patch.object(cli, "log", side_effect=lambda message, *a, **k: logs.append(str(message))):
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "off",
                                               "--local-ai-batch", "1", "--local-ai-detail-tile", "0")), 0)
        self.assertEqual(seen, ["claude", "codex-default"])                            # same request, next plan's model
        self.assertEqual(self.record()["local_first"]["review"]["status"], "reviewed")
        self.assertTrue(any("ChatGPT 구독으로 넘어갑니다" in line for line in logs))

    def test_last_plan_at_limit_preserves_pending_review_and_leaves_the_key_alone_unless_allowed(self):
        from yeone_ocr import claude_subscription
        self.confidence = 20
        seen = []
        signed_in = {"usable": True, "plan": "max", "reason": None, "installed": True}
        with patch.object(claude_subscription, "SubscriptionClient", return_value=self._limited(seen)), \
                patch.object(claude_subscription, "status", return_value=signed_in):
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "off",
                                               "--local-ai-batch", "1", "--local-ai-detail-tile", "0")), 4)
        self.assertEqual((seen, self.calls), (["claude"], []))
        self.assertEqual(self.record()["local_first"]["review"]["status"], "failed")

    def test_ai_page_reading_goes_into_the_document_not_the_engine_reading(self):
        from yeone_ocr import ai_page, claude_subscription as subscription
        self.recognized_text = "天地玄黄宇宙洪荒"
        sent = []

        class FakeCLI:
            subscription = True

            def request(self, **kwargs):
                sent.append(kwargs)
                return json.dumps({"lines": ["天地玄黃宇宙洪荒"], "uncertain": []}), True, "end_turn", {"input_tokens": 100, "output_tokens": 50}, "opus"
        with patch.object(subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}), \
                patch.object(subscription, "SubscriptionClient", return_value=FakeCLI()):
            self.assertEqual(command(self.args("--local-ai-page", "prefer", "--no-local-ai-double", "--no-local-ai-review")), 0)
            initial = self.record()
            self.assertEqual(initial["usage"], {"calls": 1, "prompt_tokens": 100, "output_tokens": 50, "thinking_tokens": 0})
            self.assertFalse(initial["local_first"]["ai_page"]["cached"])
            self.assertEqual(cli.LOCAL_PAGE_CALLS, 1)
            self.assertEqual(command(self.args("--local-ai-page", "prefer", "--no-local-ai-double", "--no-local-ai-review", "--local-resume", "all")), 0)
            self.assertEqual(cli.LOCAL_PAGE_CALLS, 0)
        rec = self.record()
        self.assertEqual(rec["usage"], initial["usage"])   # cache reuse never adds another stored response
        self.assertTrue(rec["local_first"]["ai_page"]["cached"])
        self.assertEqual(rec["local_first"]["ai_page"]["usage"], rec["usage"])
        from yeone_ocr.report import make_report
        report = make_report(Work(str(self.source), str(self.work), initialize=False), 1)
        self.assertIn("호출 1회", report)
        self.assertIn("새 쪽 판독 호출 없음", report)
        self.assertIn("이번 실행의 새 호출 수나 청구 금액이 아닙니다", report)
        self.assertIn("天地玄黃宇宙洪荒", json.dumps(rec["merged"], ensure_ascii=False))
        # 黄 (engine) / 黃 (AI) is one glyph in two scripts: the AI's form goes in, without a mark to check
        self.assertEqual((rec["local_first"]["ai_page"]["script_taken"], rec["local_first"]["ai_page"]["taken"]), (1, 0))
        self.assertEqual(rec["local_grades"], [])
        project = ComparisonProject.load(rec["local_first"]["project_path"])
        self.assertEqual(project.text(1), "天地玄黄宇宙洪荒")                  # engine reading kept for the editor
        self.assertEqual(len(sent), 1)
        self.assertEqual(rec["local_first"]["options"], {"ai_page": "prefer"})

    level = "precise"

    def _double(self, readings, answers=(), *options, run=command):
        """Run one page with two AI readings and the enlarged second look answered from `answers`."""
        from yeone_ocr import claude_subscription as subscription
        sent, looks = [], list(answers)
        import threading
        lock, queue = threading.Lock(), list(readings)

        class FakeCLI:
            subscription = True

            def request(self, **kwargs):
                with lock:
                    sent.append(kwargs)
                    if "lines" in kwargs["schema"]["properties"]:
                        value = queue.pop(0)
                        if isinstance(value, Exception):
                            raise value
                        body = {"lines": value.split("\n"), "uncertain": []}
                    else:
                        body = {"answers": looks.pop(0)}
                return json.dumps(body), True, "end_turn", {"input_tokens": 100, "output_tokens": 50}, "opus"
        with patch.object(subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}), \
                patch.object(subscription, "SubscriptionClient", return_value=FakeCLI()):
            code = run(self.args("--local-ai-auth", "subscription", "--local-ai-page", "prefer",
                                 "--local-ai-level", self.level, *options))
        return code, sent

    def test_a_page_finished_before_the_forms_switch_counted_is_not_read_again(self):
        from yeone_ocr import local_first
        text = self.recognized_text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        self.level = "precise"
        old = ("--no-local-ai-review", "--no-korean-forms")
        with patch.object(local_first, "_korean_forms", lambda _args: True):         # as 1.2.84 wrote the key
            self.assertEqual(len(self._double([text], (), "--no-local-ai-double", *old)[1]), 1)
        self.level = "economy"
        self.assertEqual(self._double([text], (), *old)[1], [])

    def test_economy_reads_a_page_once_and_marks_what_the_engine_saw_differently(self):
        self.level = "economy"
        self.recognized_text = "天地玄黃字宙洪荒日月盈昃辰宿列張"
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        code, sent = self._double([text])
        self.assertEqual((code, len(sent)), (0, 1))
        self.assertIn(sent[0]["model_name"], ("sonnet", "opus"))
        self.assertTrue(sent[0]["effort"])
        record = self.record()
        self.assertEqual(self._body(record), text)
        self.assertEqual([(g["start"], g["end"], g["grade"]) for g in record["local_grades"]], [(4, 5, "red")])
        self.assertEqual(record["local_first"]["ai_page"]["economy"], "ai-economy-v1")
        self.assertEqual(self._double([])[1], [])                     # finished: not asked again
        self.level = "precise"
        code, sent = self._double([text])                             # another way of reading: only its other reading is new
        self.assertEqual([(s["model_name"], s["effort"]) for s in sent if "lines" in s["schema"]["properties"]], [("sonnet", "low")])

    def _engines(self, installed):
        """Installed engines (name -> text) instead of the one of ``recognize``; the list says what each call ran."""
        ran = []

        def engines(project, number, *, only=None, exclude=(), **kwargs):
            names = [e for e in installed if e not in exclude]
            ready, names = names, [e for e in names if only and e in only] or names
            stored = {run["engine"] for run in project.page(number)["runs"]}
            new = [e for e in names if e not in stored]
            for engine in new:
                ran.append((number, engine))
                text = installed[engine]
                project.add_result({"kind": "recognition", "schema_version": 1, "engine": engine,
                    "coordinate_system": "rendered-image pixels, xyxy", "text": text,
                    "words": [{"text": text, "bbox": [40, 20, 160, 70], "confidence": 99, "block": 1, "paragraph": 1, "line": 1}] if text else [],
                    "source_path": str(project.source_path), "source_sha256": project.source_sha256,
                    "page_number": number, "image_width": 400, "image_height": 200, "engine_version": "synthetic",
                    "languages": "chi_tra", "psm": None, "duration_seconds": 0, "preprocessing": {}, "engine_metadata": {}},
                    request={"profile": "traditional", "direction": "horizontal", "dpi": 300, "engine_root": None, "policy": "local-three-engine-v1"})
            best = next((e for e in names if installed[e]), None)          # the first one named is the best
            if best:
                project.choose_baseline(number, best, automatic=True)
            kwargs["on_result"](None)
            return {"cancelled": False, "completed": new, "skipped": [e for e in names if e not in new],
                    "left_out": [e for e in ready if e not in names], "errors": {}, "selection": {"selected_engine": best}}
        return ran, patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=engines)

    def test_economy_runs_one_engine_on_a_new_page_and_keeps_it_that_way(self):
        self.level = "economy"
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        ran, engines = self._engines({"surya": text, "tesseract": text.replace("宇", "字")})
        with engines:
            self.assertEqual(self._double([text])[0], 0)
            self.assertEqual(ran, [(1, "tesseract")])
            self.assertEqual([(g["start"], g["end"]) for g in self.record()["local_grades"]], [(4, 5)])
            with patch.object(cli, "log") as said:
                self.assertEqual(self._double([])[1], [])             # finished: neither the AI nor another engine
            self.assertFalse([c for c in said.call_args_list if "속도:" in str(c)])      # nothing was read
            self.assertEqual(ran, [(1, "tesseract")])

    def test_the_fast_way_has_the_ai_read_a_garbled_page_and_keeps_that_reading(self):
        from yeone_ocr import local_first
        self.level = "economy"
        fast = ("--ocr-strategy", "local-fast-review", "--local-ai-page", "off")
        self.recognized_text = "콩뎌퓨 두르커, 냅찬쥬 혹 0 벼믈가 라더니, ; 쿡쳐보늘지 _ 노이 퓹 샌 두 < 흔더지 QX 鯨帆 6 멘처롱지 @ 킷뎌푸의쟁낱"
        text = "콩을 두르고 냄비에 볶다가 벼를 넣으라 하더니, 국을 보는 이는 솥에서 두 번 흔들어 鯨帆을 메고 가던 것을 보았다 하였다."
        with patch.object(cli, "make_textlayer", wraps=cli.make_textlayer) as built, patch.object(cli, "log") as said:
            code, sent = self._double([text], [[]] * 8, *fast)
        whole = [s for s in sent if "lines" in s["schema"]["properties"]]
        self.assertEqual((len(whole), built.call_count), (1, 1))          # the documents are made once, after it
        self.assertEqual(self._body(self.record()), text)
        self.assertTrue([c for c in said.call_args_list if "판독이 깨진 1쪽(1쪽)" in str(c)])
        before = self.record()
        with patch.object(local_first, "_run_command", wraps=local_first._run_command) as rounds:
            _code, sent = self._double([], (), *fast)
        self.assertEqual((sent, rounds.call_count), ([], 1))              # the next fast run leaves the AI's reading
        after = self.record()
        self.assertEqual([after["local_first"][k] for k in ("ai_page", "review")], [before["local_first"][k] for k in ("ai_page", "review")])
        self.assertEqual((self._body(after), after["local_grades"]), (text, before["local_grades"]))
        after["local_first"]["ai_page"]["provisional"] = True             # another plan had read it for now
        Work(str(self.source), str(self.work), initialize=False).save_record(1, after)
        with patch.object(local_first, "_run_command", wraps=local_first._run_command) as rounds:
            self._double([text] * 2, [[]] * 8, *fast)
        self.assertEqual(rounds.call_count, 2)
        self.assertFalse(self.record()["local_first"]["ai_page"].get("provisional"))

    def test_a_garbled_page_the_ai_cannot_read_is_said_to_be_left_and_the_documents_are_made(self):
        self.level = "economy"
        fast = ("--ocr-strategy", "local-fast-review", "--local-ai-page", "off")
        self.recognized_text = "콩뎌퓨 두르커, 냅찬쥬 혹 0 벼믈가 라더니, ; 쿡쳐보늘지 _ 노이 퓹 샌 두 < 흔더지 QX 鯨帆 6 멘처롱지 @ 킷뎌푸의쟁낱"
        with patch.object(cli, "make_textlayer", wraps=cli.make_textlayer) as built, patch.object(cli, "log") as said:
            code, _sent = self._double([ValueError("unusable")] * 6, [[]] * 8, *fast)
        self.assertEqual((code, built.call_count), (4, 1))
        self.assertEqual(self.record()["local_first"]["review"]["status"], "pending")
        self.assertIn("1쪽은 AI도 읽지 못해", str(said.call_args_list))

    def test_stopping_between_the_two_rounds_is_not_a_success(self):
        from yeone_ocr import local_first
        self.recognized_text = "콩뎌퓨 두르커, 냅찬쥬 혹 0 벼믈가 라더니, ; 쿡쳐보늘지 _ 노이 퓹 샌 두 < 흔더지 QX 鯨帆 6 멘처롱지 @ 킷뎌푸의쟁낱"
        self.level, first = "economy", local_first._command_with_engines

        def stopped(args, **kwargs):
            rc = first(args, **kwargs)
            cli.CANCEL.set()
            return rc
        try:
            with patch.object(local_first, "_command_with_engines", side_effect=stopped) as rounds:
                code, _sent = self._double([], [[]] * 8, "--ocr-strategy", "local-fast-review", "--local-ai-page", "off")
        finally:
            cli.CANCEL.clear()
        self.assertEqual((code, rounds.call_count), (130, 1))

    def test_a_chosen_page_is_read_again_with_care_and_no_document_is_made(self):
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        self.level = "economy"
        self.recognized_text = text.replace("宇", "字")
        self._double([text])
        with patch.object(cli, "make_textlayer") as pdf, patch.object(cli, "cmd_build") as built:
            sent = self._double([text, text], [[]] * 6, "--ocr-strategy", "local-fast-review", "--pages", "1", "--reread", run=cli.cmd_run)[1]
            self.assertTrue([s for s in sent if "lines" in s["schema"]["properties"]])
            self.assertEqual((pdf.called, built.called), (False, False))
        self.assertNotIn("economy", {k for k, v in self.record()["local_first"]["ai_page"].items() if v})
        self.assertEqual(self._body(self.record()), text)
        with patch.object(cli, "log") as said:
            code = cli.cmd_run(self.args("--reread"))
        self.assertEqual((code, "--pages" in str(said.call_args_list)), (2, True))

    def test_the_fast_way_reads_a_clean_page_as_before(self):
        self.level = "economy"
        self.recognized_text = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往秋收冬藏閏餘成歲律呂調陽雲騰致雨露結爲霜金生麗水"
        _code, sent = self._double([], [[]] * 8, "--ocr-strategy", "local-fast-review", "--local-ai-page", "off")
        self.assertFalse([s for s in sent if "lines" in s["schema"]["properties"]])

    def test_economy_leaves_a_page_other_engines_read_as_it_is(self):
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        ran, engines = self._engines({"surya": text, "tesseract": text})
        with engines:
            self.level = "precise"
            self._double([text, text])
            self.assertEqual(ran, [(1, "surya"), (1, "tesseract")])
            self.level = "economy"
            self.assertEqual(self._double([])[1], [])
            page = ComparisonProject.load(self.record()["local_first"]["project_path"]).page(1)
            self.assertEqual({r["id"]: r["engine"] for r in page["runs"]}[page["baseline_run_id"]], "surya")
            self.assertEqual(len(ran), 2)

    def test_every_engine_reads_where_the_one_engine_or_the_ai_gave_nothing(self):
        self.level = "economy"
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        ran, engines = self._engines({"surya": text, "tesseract": ""})
        with engines:
            self.assertEqual(self._double([text])[0], 0)
        self.assertEqual(ran, [(1, "tesseract"), (1, "surya")])
        self.work = self.root / "second"
        ran, engines = self._engines({"surya": text, "tesseract": text.replace("宇", "字")})
        with engines:
            with patch.object(cli, "PROGRESS") as told:
                _code, sent = self._double([ValueError("unusable")] * 6, (), "--no-local-ai-review")
            stages = [call.args[0] for call in told.call_args_list]
            self.assertIn("read", stages[stages.index("again"):])         # the bar starts over for the second round
            self.assertEqual(ran, [(1, "tesseract"), (1, "surya")])
            self.assertEqual(self._body(self.record()), text)             # the better engine's text, not the witness's
            count = len(ran)
            self._double([text], (), "--no-local-ai-review")
            self.assertEqual(len(ran), count)
        self.assertEqual(self._body(self.record()), text)

    def test_a_page_whose_ai_reading_was_not_trusted_gets_the_best_engine_and_one_review(self):
        """A short answer, then two readings that disagree: the engine's text stays the document's."""
        self.level = "economy"
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張寒來暑往秋收冬藏"
        ran, engines = self._engines({"surya": text, "tesseract": text.replace("宇宙", "字笛")})
        with engines:
            _code, sent = self._double(["天地", "閏餘成歲律呂調陽雲騰致雨", "金生麗水玉出崑岡劍號巨闕",
                                        "珠稱夜光果珍李柰菜重芥薑", "海鹹河淡鱗潛羽翔龍師火帝", "鳥官人皇始制文字乃服衣裳"], [[]] * 8)
        self.assertEqual(ran, [(1, "tesseract"), (1, "surya")])
        self.assertEqual(self._body(self.record()), text)
        self.assertNotIn("checks", self.record()["local_first"]["ai_page"])
        self.assertEqual(len([s for s in sent if "items" in s["schema"]["properties"]]), 1)     # about the better text only

    def test_no_second_round_without_another_engine(self):
        from yeone_ocr import local_first
        self.level = "economy"
        ran, engines = self._engines({"tesseract": "天地玄黃宇宙洪荒日月盈昃辰宿列張"})
        with engines, patch.object(local_first, "_run_command", wraps=local_first._run_command) as rounds:
            self._double([ValueError("unusable")] * 4, (), "--no-local-ai-review")
        self.assertEqual((ran, rounds.call_count), ([(1, "tesseract")], 1))

    def test_a_page_finished_with_one_engines_own_text_gets_the_others_next_time(self):
        """Stopped between the two rounds, or read before the AI: not left with the weakest engine for good."""
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        ran, engines = self._engines({"tesseract": text.replace("宇", "字")})
        with engines:
            command(self.args("--local-ai-page", "off", "--no-local-ai-review"))
        record = self.record()
        record["local_first"]["review"]["status"] = "no-api-needed"
        Work(str(self.source), str(self.work), initialize=False).save_record(1, record)
        self.level = "economy"
        ran, engines = self._engines({"surya": text, "tesseract": text})
        with engines:
            self._double([text])
        self.assertEqual(ran, [(1, "surya")])

    def test_all_engines_can_be_asked_for(self):
        self.level = "economy"
        text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        ran, engines = self._engines({"surya": text, "tesseract": text})
        with engines:
            self._double([text], (), "--local-all-engines")
            self.assertEqual(ran, [(1, "surya"), (1, "tesseract")])
        self.work = self.root / "second"
        ran, engines = self._engines({"surya": text, "tesseract": text})
        with engines:
            self._double([text])
            self.level = "precise"                                        # the window says it uses every engine
            self._double([text])
        self.assertEqual(ran, [(1, "tesseract"), (1, "surya")])

    def test_economy_does_not_read_a_page_again_that_was_read_twice(self):
        text = "그렇다면 어째서 一小一多하다는 말인가"
        self._double([text, text])
        self.level = "economy"
        self.assertEqual(self._double([])[1], [])
        self.assertEqual(self._body(self.record()), text)

    def test_economy_prefers_the_measured_plan_and_keeps_a_named_one(self):
        from types import SimpleNamespace
        from yeone_ocr import subscriptions
        from yeone_ocr.local_first import _prefer_measured_plan
        fake = SimpleNamespace(log=lambda _text: None)
        with patch.object(subscriptions, "status", return_value={"usable": True}):
            args = self.args("--local-ai-split", "--local-ai-auth", "subscription")
            _prefer_measured_plan(args, fake)
            self.assertEqual((args.local_ai_plan, args.local_ai_split), ("claude", False))
            args = self.args("--local-ai-split", "--local-ai-auth", "subscription", "--local-ai-level", "precise")
            _prefer_measured_plan(args, fake)
            self.assertEqual((args.local_ai_plan, args.local_ai_split), ("claude", False))
            args = self.args("--local-ai-split", "--local-ai-auth", "subscription", "--local-ai-plan", "gemini")
            _prefer_measured_plan(args, fake)
            self.assertTrue(args.local_ai_split)
            # Without page reading the plans only check spans: the same first choice, the same named plan.
            for options in (("--local-ai-page", "off"), ("--local-review-only",)):
                for sign_in in (("--local-ai-auth", "subscription"), ("--local-ai-auth", "auto")):        # the window names it, a command need not
                    args = self.args("--local-ai-split", *sign_in, *options)
                    _prefer_measured_plan(args, fake)
                    self.assertEqual((args.local_ai_plan, args.local_ai_split), ("claude", False), options)
                args = self.args("--local-ai-split", "--local-ai-auth", "subscription", *options)
                _prefer_measured_plan(args, fake)
                self.assertEqual((args.local_ai_plan, args.local_ai_split), ("claude", False), options)
                args = self.args("--local-ai-split", "--local-ai-auth", "subscription", "--local-ai-plan", "chatgpt", *options)
                _prefer_measured_plan(args, fake)
                self.assertEqual((args.local_ai_plan, args.local_ai_split), ("chatgpt", True), options)
            args = self.args("--local-ai-split", "--local-ai-auth", "subscription", "--local-ai-page", "off", "--no-local-ai-review")
            _prefer_measured_plan(args, fake)
            self.assertTrue(args.local_ai_split)
        with patch.object(subscriptions, "status", return_value={"usable": False}):
            args = self.args("--local-ai-split", "--local-ai-auth", "subscription", "--local-ai-page", "off")
            _prefer_measured_plan(args, fake)
            self.assertEqual((args.local_ai_plan, args.local_ai_split), (None, True))

    CLAUDE = "天地玄黃宇宙洪荒日月盈昃辰宿列張"

    def _claude_limit(self, *options, claude, seconds=1.0, others=("gemini", "chatgpt"), between=None, level="economy"):
        """A run whose Claude plan answers from ``claude`` (an exception: its limit). -> (code, who was asked, log)"""
        from yeone_ocr import cli, gemini_quota, local_first, subscriptions
        from yeone_ocr.claude_subscription import SubscriptionError
        asked, said, answers = [], [], list(claude)
        texts = {"gemini": self.CLAUDE.replace("宙", "宇"), "chatgpt": self.CLAUDE.replace("荒", "流")}

        class Fake:
            subscription = True

            def __init__(self, plan):
                self.plan = plan

            def request(self, **kwargs):
                asked.append(self.plan)
                text = answers.pop(0) if self.plan == "claude" else texts[self.plan]
                if isinstance(text, Exception):
                    raise text
                if text is None:
                    error = SubscriptionError("usage limit reached")
                    error.kind, error.retry_after = "limit", seconds
                    raise error
                return json.dumps({"lines": [text], "uncertain": []}), True, "end_turn", {"input_tokens": 1}, {"claude": "claude-x"}.get(self.plan, self.plan)
        wait = local_first._wait_for_limit

        def waiting(pages, program):
            if between is not None:
                between()
            return wait(pages, program)
        real = subscriptions.module
        with patch.object(subscriptions, "status", side_effect=lambda plan, *a, **k: {"usable": plan == "claude" or plan in others}), \
                patch.object(subscriptions, "module", side_effect=lambda plan: _Module(real(plan), Fake(plan))), \
                patch.object(gemini_quota, "inventory", return_value={"models": []}), \
                patch.object(local_first, "_wait_for_limit", side_effect=waiting), \
                patch.object(cli, "log", side_effect=lambda text, *a, **k: said.append(str(text))):
            code = command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "prefer", "--local-ai-level", level,
                                     "--local-ai-limit", "provisional", *options))
        return code, asked, "\n".join(said)

    def test_a_page_read_provisionally_at_the_limit_is_read_again_in_the_same_run(self):
        self.recognized_text = self.CLAUDE
        first = []
        code, asked, said = self._claude_limit(claude=[None, self.CLAUDE], between=lambda: first.append(self.record()))
        self.assertEqual((code, asked), (0, ["claude", "chatgpt", "gemini", "claude"]))
        self.assertEqual(self._body(first[0]), self.CLAUDE.replace("荒", "流"))       # a document meanwhile
        self.assertEqual(first[0]["local_first"]["review"]["status"], "pending")
        self.assertEqual(first[0]["local_first"]["ai_page"]["provisional"], ["ChatGPT", "Gemini"])
        red = {i for g in first[0]["local_grades"] for i in range(g["start"], g["end"])}
        self.assertTrue({5, 7} <= red)                                    # where the two plans read otherwise
        record = self.record()
        self.assertEqual((self._body(record), record["local_first"]["review"]["status"]), (self.CLAUDE, "reviewed"))
        self.assertNotIn("provisional", record["local_first"]["ai_page"])
        self.assertIn("임시 판독", said)

    def test_a_weekly_limit_ends_the_run_and_the_next_one_reads_only_with_the_measured_plan(self):
        self.recognized_text = self.CLAUDE
        code, asked, said = self._claude_limit(claude=[None], seconds=3 * 86400)
        self.assertEqual((code, asked), (4, ["claude", "chatgpt", "gemini"]))
        self.assertIn("다시 실행하면", said)
        code, asked, _said = self._claude_limit(claude=[None], seconds=3 * 86400)
        self.assertEqual((code, asked), (4, ["claude"]))                  # still closed: the stored readings are used
        code, asked, _said = self._claude_limit(claude=[self.CLAUDE])
        self.assertEqual((code, asked, self._body(self.record())), (0, ["claude"], self.CLAUDE))

    def test_waiting_asks_no_other_plan_and_finishing_elsewhere_does_not_wait(self):
        self.recognized_text = self.CLAUDE
        code, asked, _said = self._claude_limit("--local-ai-limit", "wait", claude=[None, self.CLAUDE])
        self.assertEqual((code, asked, self._body(self.record())), (0, ["claude", "claude"], self.CLAUDE))

    def test_finishing_with_another_plan_does_not_come_back(self):
        self.recognized_text = self.CLAUDE
        _code, asked, _said = self._claude_limit("--local-ai-limit", "other", claude=[None], seconds=9999)
        self.assertEqual((asked.count("claude"), asked[1]), (1, "chatgpt"))
        self.assertNotIn("gemini", asked)

    def test_a_page_corrected_while_waiting_is_left_to_the_person(self):
        self.recognized_text = self.CLAUDE

        def correct():
            project = ComparisonProject.load(self.record()["local_first"]["project_path"])
            text = project.text(1)
            project.set_text(1, text.replace("天", "夫"))
            project.save()
        code, asked, _said = self._claude_limit(claude=[None, self.CLAUDE], between=correct)
        self.assertEqual((code, asked), (4, ["claude", "chatgpt", "gemini"]))        # not asked again, not called finished
        self.assertIn("夫", ComparisonProject.load(self.record()["local_first"]["project_path"]).text(1))
        first = self.record()["local_first"]
        self.assertEqual(first["review"]["status"], "needs-local-review")
        self.assertTrue(first["ai_page"]["provisional"])
        self.assertEqual(self._claude_limit(claude=[self.CLAUDE])[1], [])

    def _two_pages(self):
        import pymupdf
        self.source = self.root / "two.pdf"
        with pymupdf.open() as doc:
            for n in range(2):
                doc.new_page(width=96, height=48).draw_rect((5 + n * 30, 5, 25 + n * 30, 20), fill=(0, 0, 0))
            doc.save(self.source)
        self.recognized_text = self.CLAUDE

    def test_checking_unfinished_reviews_does_not_finish_a_provisional_page(self):
        self.recognized_text = self.CLAUDE
        self._claude_limit(claude=[None], seconds=3 * 86400)
        self.assertEqual(self._claude_limit("--local-review-only", claude=[])[:2], (4, []))
        self.assertEqual(self.record()["local_first"]["review"]["status"], "pending")
        self.assertEqual(self._claude_limit(claude=[self.CLAUDE])[:2], (0, ["claude"]))
        self.assertEqual(self._body(self.record()), self.CLAUDE)

    def test_one_page_that_times_out_does_not_send_the_next_pages_to_other_plans(self):
        self._two_pages()
        code, asked, _said = self._claude_limit("--local-ai-pages", "1", claude=[TimeoutError("t"), self.CLAUDE, TimeoutError("t")])
        self.assertEqual((code, asked), (4, ["claude", "chatgpt", "gemini", "claude", "claude"]))   # once more, then left for the next run
        self.assertEqual([self.record(n)["local_first"]["review"]["status"] for n in (1, 2)], ["pending", "reviewed"])

    def test_the_limit_is_kept_to_with_the_span_review_switched_off(self):
        self.recognized_text = self.CLAUDE
        code, asked, _said = self._claude_limit("--no-local-ai-review", claude=[None, self.CLAUDE])
        self.assertEqual(asked, ["claude", "chatgpt", "gemini", "claude"])
        self.assertEqual((code, self._body(self.record())), (0, self.CLAUDE))

    def test_after_the_wait_only_the_pages_the_limit_left_are_read(self):
        self._two_pages()
        self._claude_limit("--pages", "1", claude=[None], seconds=3 * 86400)
        code, asked, _said = self._claude_limit("--local-resume", "continue", claude=[None, self.CLAUDE])
        self.assertEqual((code, asked), (4, ["claude", "chatgpt", "gemini", "claude"]))
        self.assertEqual([self.record(n)["local_first"]["review"]["status"] for n in (1, 2)], ["pending", "reviewed"])

    def test_the_last_round_is_not_followed_by_a_wait(self):
        from yeone_ocr import local_first
        self.recognized_text = self.CLAUDE
        waits = []
        with patch.object(local_first, "MAX_LIMIT_ROUNDS", 1):
            self._claude_limit(claude=[None], between=lambda: waits.append(1))
        self.assertEqual(waits, [])

    def test_a_limit_noted_by_the_last_run_does_not_switch_ai_reading_off(self):
        from yeone_ocr import subscriptions
        self.recognized_text = self.CLAUDE
        subscriptions.mark_exhausted("claude", "usage limit", 9999, kind="limit")
        code, asked, _said = self._claude_limit("--local-ai-page", "auto", claude=[self.CLAUDE], others=())
        self.assertEqual((code, asked), (0, ["claude"]))

    def test_without_another_plan_the_page_waits_with_its_engine_text(self):
        self.recognized_text = self.CLAUDE
        code, asked, _said = self._claude_limit(claude=[None, self.CLAUDE], others=())
        self.assertEqual((code, asked, self._body(self.record())), (0, ["claude", "claude"], self.CLAUDE))

    def _body(self, record):
        from yeone_ocr.schema import PageReading, paragraph_text
        return "\n".join(paragraph_text(p) for r in PageReading.model_validate(record["merged"]).regions
                         for p in r.paragraphs)

    def test_two_agreeing_ai_readings_are_the_page_even_when_the_engine_could_not_read_it(self):
        self.recognized_text = "夫三口卜丨一乙日曰"                     # nothing in common with the page
        self.confidence = 20                                          # the span review would have had plenty to ask
        text = "그렇다면 어째서 一小一多하다는 말인가"
        code, sent = self._double([text, text])
        self.assertEqual((code, len(sent)), (0, 2))                   # no span review after two equal readings
        record = self.record()
        self.assertEqual(self._body(record), text)
        self.assertTrue(record["local_first"]["ai_page"]["policy"].startswith("ai-check-"))
        self.assertEqual(record["local_first"]["review"]["status"], "reviewed")
        self.assertEqual((record["local_grades"], record["usage"]["calls"]), ([], 2))
        self.assertEqual(self._double([], [])[1], [])                 # the finished page is not asked again

    def test_a_failed_second_reading_falls_back_to_the_single_reading(self):
        self.recognized_text = "天地玄黄宇宙洪荒"
        code, sent = self._double(["天地玄黃宇宙洪荒", RuntimeError("끊김")], (), "--no-local-ai-review")
        self.assertEqual(code, 0)
        self.assertIn(self._body(self.record()), ("天地玄黃宇宙洪荒", "天地玄黄宇宙洪荒"))
        self.assertNotIn("policy", self.record()["local_first"].get("ai_page") or {})

    def _output(self, record):
        from yeone_ocr.local_reading import corrected_output_records
        return corrected_output_records([record], self.source)[0]

    def test_a_person_goes_on_correcting_the_ai_text_not_the_engine_text(self):
        self.recognized_text = "夫三口卜丨一乙日曰"
        text = "그렇다면 어째서 一小一多하다는 말인가"
        self.assertEqual(self._double([text, text])[0], 0)
        record = self.record()
        path = record["local_first"]["project_path"]
        project = ComparisonProject.load(path)
        self.assertEqual(project.text(1), text)                        # what the editor shows
        self.assertEqual(self._body(self._output(record)), text)
        project.set_text(1, text.replace("말인가", "말이다"))
        project.save()
        self.assertEqual(self._body(self._output(record)), text.replace("말인가", "말이다"))
        self.assertEqual(self._double([], [])[1], [])                  # a person's page is not read again
        project = ComparisonProject.load(path)
        self.assertEqual(project.text(1), text.replace("말인가", "말이다"))
        project.undo_edit(1)
        project.save()
        self.assertEqual(self._body(self._output(record)), text)
        project.undo_edit(1)                                           # the AI text itself: back to the engine
        project.save()
        self.assertEqual(project.text(1), self.recognized_text)
        from yeone_ocr.local_first import _human_edited
        self.assertTrue(_human_edited(project.page(1)))

    def test_a_recheck_that_could_not_finish_is_taken_up_again(self):
        from yeone_ocr import ai_check
        self.recognized_text = "天地咸黃宇宙洪荒"
        wrong = "天地威黃宇宙洪荒"
        with patch.object(ai_check, "_ask", side_effect=RuntimeError("사용 한도")):
            code, sent = self._double([wrong, wrong])
        self.assertEqual((code, len(sent)), (4, 2))                    # 4: the check is still to be done
        record = self.record()
        self.assertEqual(record["local_first"]["review"]["status"], "pending")
        self.assertTrue(record["local_grades"])
        looks = [{"id": 1, "seen": "地咸黃", "printed": "咸", "clear": True}]
        code, sent = self._double([], [looks, looks])
        self.assertEqual((code, len(sent)), (0, 2))                    # the readings are not paid for again
        self.assertEqual(self._body(self.record()), self.recognized_text)
        self.assertEqual(self.record()["local_first"]["review"]["status"], "reviewed")

    def test_the_failed_one_of_two_readings_is_tried_again(self):
        self.recognized_text = "天地玄黃宇宙洪荒"
        self.assertEqual(self._double([self.recognized_text, RuntimeError("끊김")])[0], 0)
        self.assertTrue(self.record()["local_first"]["ai_page"]["single_reading"])
        code, sent = self._double([self.recognized_text])
        self.assertEqual((code, len(sent)), (0, 1))
        self.assertIn("policy", self.record()["local_first"]["ai_page"])

    def test_human_edits_win_over_the_checked_ai_reading(self):
        from yeone_ocr import local_first
        project = ComparisonProject.open(self.source)
        self.recognize(project, 1, on_result=lambda _: None)
        page_ai = {"text": "天地玄黃宇宙洪荒", "verified": True, "mode": "prefer", "uncertain": [], "open": []}
        self.assertTrue(local_first._checked_page(project, 1, page_ai))
        self.assertFalse(local_first._checked_page(project, 1, {**page_ai, "mode": "witness"}))
        self.assertFalse(local_first._checked_page(project, 1, {**page_ai, "verified": False}))
        project.set_text(1, "사람이 고친 글")
        self.assertFalse(local_first._checked_page(project, 1, page_ai))

    def test_page_usage_adds_to_review_even_when_merge_does_not_use_response(self):
        from yeone_ocr import local_first
        project = ComparisonProject.open(self.source)
        self.recognize(project, 1, on_result=lambda _: None)
        reviews = [{"metadata": {"usage": {"input_tokens": 12, "output_tokens": 8}}}]
        args = self.args("--local-ai-page", "prefer")
        for text in (self.recognized_text, "", "甲乙丙丁戊己庚辛"):
            with self.subTest(text=text), patch.object(local_first, "_review_summary", return_value=([], reviews)):
                rec = local_first._record(project, 1, args, None, 0, {"status": "no-api-needed"}, extras={"ai_page": {
                    "text": text, "mode": "prefer", "model": "fake", "cached": False,
                    "usage": {"prompt_token_count": 100, "candidates_token_count": 50, "thoughts_token_count": 3}}})
                self.assertEqual(rec["usage"], {"calls": 2, "prompt_tokens": 112, "output_tokens": 58, "thinking_tokens": 3})
                self.assertEqual(rec["local_first"]["ai_page"]["used"], text == self.recognized_text)
                self.assertEqual(local_first._resume_done(rec, args, rec["local_first"]["resume_key"], True), bool(text))

    def test_response_usage_only_keeps_finite_nonnegative_public_counts(self):
        from yeone_ocr.local_first import _response_usage
        self.assertEqual(_response_usage({"input_tokens": True, "output_tokens": -2,
                                         "thoughts_token_count": float("nan"), "secret": "do-not-store"}),
                         {"calls": 1, "prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0})
        self.assertEqual(_response_usage(None), {"calls": 1, "prompt_tokens": 0, "output_tokens": 0, "thinking_tokens": 0})

    def test_ai_page_without_sign_in_keeps_the_engine_reading(self):
        from yeone_ocr import claude_subscription as subscription
        with patch.object(subscription, "status", return_value={"usable": False, "reason": "로그인 필요"}):
            self.assertEqual(command(self.args("--local-ai-page", "prefer", "--no-local-ai-review")), 0)
        self.assertNotIn("ai_page", self.record()["local_first"])

    def test_signed_in_subscription_turns_on_page_reading_and_tiled_review_by_default(self):
        from yeone_ocr import claude_subscription as subscription, local_first
        args = self.args()
        with patch.dict(os.environ, {"YEONE_OCR_CLAUDE_AUTH": ""}), \
                patch.object(subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}):
            resolved = local_first._resolve_ai_defaults(args, cli)
        self.assertEqual((args.local_ai_page, args.local_ai_accept, args.local_ai_detail_tile, args.local_ai_batch,
                          args.local_ai_auth), ("prefer", True, 1024, 4, "subscription"))
        self.assertEqual(resolved["ai_page"], "prefer")
        args = self.args("--local-ai-page", "off")
        with patch.dict(os.environ, {"YEONE_OCR_CLAUDE_AUTH": ""}), \
                patch.object(subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}):
            local_first._resolve_ai_defaults(args, cli)
        self.assertEqual(args.local_ai_page, "off")                                   # explicit choice wins
        args = self.args()
        with patch.dict(os.environ, {"YEONE_OCR_CLAUDE_AUTH": ""}), \
                patch.object(subscription, "status", return_value={"usable": False, "reason": "로그인 필요"}):
            local_first._resolve_ai_defaults(args, cli)
        self.assertEqual((args.local_ai_page, args.local_ai_accept, args.local_ai_batch), ("off", False, 1))
        self.assertIsNone(args.local_ai_auth)

    def test_finished_page_is_passed_over_on_the_next_run_without_cropping_planning_or_writing(self):
        from yeone_ocr import local_first
        self.confidence = 20
        self.assertEqual(command(self.args()), 0)                                       # reviewed through the API
        self.assertEqual(len(self.calls), 1)
        record = self.record()
        self.assertEqual(record["local_first"]["review"]["status"], "reviewed")
        logs = []
        forbidden = AssertionError("끝난 쪽을 다시 계획함")
        with patch("yeone_ocr.comparison_ai.prepare_plan", side_effect=forbidden), \
                patch.object(local_first, "_save_record", side_effect=AssertionError("끝난 쪽 기록을 다시 씀")), \
                patch.object(cli, "log", side_effect=lambda message, *a, **k: logs.append(str(message))):
            self.assertEqual(command(self.args()), 0)
        self.assertEqual(len(self.calls), 1)                                            # no new call
        self.assertTrue(any("1쪽: 끝난 쪽 — 같은 조건이라 건너뜀 · AI 검증 끝" in line for line in logs))
        self.assertEqual(self.record()["read_at"], record["read_at"])                   # the record is left as it was

    def test_a_changed_page_text_or_setting_or_an_unfinished_review_is_processed_again(self):
        from yeone_ocr import local_first
        self.confidence = 20
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            self.assertEqual(command(self.args()), 4)                                   # review pending: no key
        planned = []
        real = local_first._save_record

        def save(*args, **kwargs):
            planned.append(1)
            return real(*args, **kwargs)
        with patch.object(local_first, "_save_record", side_effect=save):
            self.assertEqual(command(self.args()), 0)                                   # pending → reviewed now
        self.assertTrue(planned); self.assertEqual(self.record()["local_first"]["review"]["status"], "reviewed")
        project = ComparisonProject.load(self.record()["local_first"]["project_path"])
        project.set_text(1, "天地玄黃宇", reason="manual")                                 # a person corrected the page
        project.save()
        planned.clear()
        with patch.object(local_first, "_save_record", side_effect=save):
            command(self.args())
        self.assertTrue(planned)                                                        # text changed: not passed over
        planned.clear()
        with patch.object(local_first, "_save_record", side_effect=save):
            command(self.args("--no-local-columns"))
        self.assertTrue(planned)                                                        # a setting changed: not passed over

    def test_resume_choice_continue_leaves_earlier_pages_unchecked_and_all_checks_them_again(self):
        from yeone_ocr import local_first
        self.confidence = 20
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            self.assertEqual(command(self.args()), 4)                                   # review pending (no key)
        engines = len(self.local_calls)
        logs = []
        with patch("yeone_ocr.comparison_ai.prepare_plan", side_effect=AssertionError("앞선 쪽을 점검함")), \
                patch.object(cli, "log", side_effect=lambda message, *a, **k: logs.append(str(message))):
            self.assertEqual(command(self.args("--local-resume", "continue")), 4)       # still incomplete: left as it was
        self.assertEqual(len(self.local_calls), engines)                                # not even the engine step
        self.assertEqual(self.calls, [])
        self.assertTrue(any("1쪽: 앞선 기록 그대로 — 바로 이어가기(점검 안 함) · AI 검증 보류" in line for line in logs))
        self.assertEqual(self.record()["local_first"]["review"]["status"], "pending")
        self.assertEqual(command(self.args()), 0)                                       # unfinished (default): sent now
        self.assertEqual(len(self.calls), 1)
        planned = []
        real = local_first._save_record
        with patch.object(local_first, "_save_record", side_effect=lambda *a, **k: planned.append(1) or real(*a, **k)):
            self.assertEqual(command(self.args("--local-resume", "all")), 0)            # finished, but checked again
        self.assertTrue(planned)
        self.assertEqual(len(self.calls), 1)                                            # finished review not bought again

    def test_requests_go_three_at_a_time_through_a_plan_and_one_by_one_through_an_api_key(self):
        from yeone_ocr import claude_subscription, comparison_ai
        self.confidence = 20
        real, seen = comparison_ai.run_plan, []

        def spy(*args, **kwargs):
            seen.append(kwargs.get("parallel"))
            return real(*args, **kwargs)

        class FakeCLI:
            subscription = True

            def request(self, *, model_name, system, prompt, images, schema):
                data = json.loads(prompt.split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
                return json.dumps({"items": [{"target_id": t["id"], "uncertain": False, "note": "ok", "proposals": []}
                                             for t in data["targets"]]}), True, "end_turn", {}, model_name
        with patch("yeone_ocr.comparison_ai.run_plan", side_effect=spy), \
                patch.object(claude_subscription, "SubscriptionClient", side_effect=lambda **_k: FakeCLI()), \
                patch.object(claude_subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}):
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "off")), 0)
            self.work = self.root / "work-api"
            self.assertEqual(command(self.args("--local-ai-auth", "api")), 0)
        self.assertEqual(seen, [3, 1])

    def test_the_fast_strategy_checks_spans_with_claude_alone(self):
        """1.2.85 handed most of these pages to the other plans although Claude was free."""
        from yeone_ocr import local_options
        with patch.object(local_options, "is_blank", return_value=False):        # the drawn test page has almost no ink
            answered, logs = self._split_run("--ocr-strategy", "local-fast-review", "--local-ai-split", plans=("gemini", "chatgpt", "claude"))
        self.assertEqual({name for name, _ in answered}, {"claude"})
        self.assertFalse(any("쪽 나눠 보내기: " in line or "AI 담당 계정" in line for line in logs))
        self.assertTrue(any("Claude 구독이 먼저 맡습니다" in line for line in logs))

    def test_split_hands_pages_to_the_signed_in_plans(self):
        from yeone_ocr import local_first
        with patch.object(local_first, "_prefer_measured_plan"):         # as when Claude is not the first choice
            answered, logs = self._split_run("--local-ai-page", "off", "--local-ai-split")
        self.assertTrue(any("쪽 나눠 보내기: Claude · ChatGPT 구독 · 빈자리 있는 계정끼리 우선순위 비중 2:1" in line for line in logs))
        self.assertTrue(any("1쪽: AI 담당 계정 · Claude 구독" in line for line in logs))
        self.assertEqual(answered, [("claude", "opus")])                               # one page: the first free plan
        self.assertEqual(self.record()["local_first"]["review"]["status"], "reviewed")

    def _split_run(self, *options, plans=("claude", "chatgpt", "gemini")):
        from yeone_ocr import chatgpt_subscription, claude_subscription
        self.confidence = 20
        answered, logs = [], []

        def fake(name):
            class FakeCLI:
                subscription = True

                def request(self, *, model_name, system, prompt, images, schema):
                    answered.append((name, model_name))
                    data = json.loads(prompt.split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
                    return json.dumps({"items": [{"target_id": t["id"], "uncertain": False, "note": "ok", "proposals": []}
                                                 for t in data["targets"]]}), True, {"claude": "end_turn", "chatgpt": "completed"}[name], {}, model_name
            return FakeCLI()
        signed_in = {"usable": True, "plan": "p", "reason": None, "installed": True}
        from yeone_ocr import subscriptions
        with patch.object(subscriptions, "PLANS", plans), \
                patch.object(claude_subscription, "SubscriptionClient", side_effect=lambda **_k: fake("claude")), \
                patch.object(chatgpt_subscription, "SubscriptionClient", side_effect=lambda **_k: fake("chatgpt")), \
                patch.object(claude_subscription, "status", return_value=signed_in), \
                patch.object(chatgpt_subscription, "status", return_value=signed_in), \
                patch.object(cli, "log", side_effect=lambda message, *a, **k: logs.append(str(message))):
            run = cli.cmd_run if "--ocr-strategy" in options else command
            self.assertEqual(run(self.args("--local-ai-auth", "subscription", *options)), 0)
        return answered, logs

    def test_page_reading_and_review_go_out_together(self):
        import threading
        from yeone_ocr import claude_subscription
        self.confidence = 20
        reading, reviewing, both = threading.Event(), threading.Event(), []

        class FakeCLI:
            subscription = True

            def request(self, *, model_name, system, prompt, images, schema):
                if "Source DATA (JSON):" in prompt:
                    reviewing.set()
                    both.append(reading.wait(10))                      # the page reading is in flight at the same time
                    data = json.loads(prompt.split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
                    return json.dumps({"items": [{"target_id": t["id"], "uncertain": False, "note": "ok", "proposals": []}
                                                 for t in data["targets"]]}), True, "end_turn", {}, model_name
                reading.set()
                both.append(reviewing.wait(10))                        # and the review does not wait for it
                return json.dumps({"lines": [self_.recognized_text], "uncertain": []}), True, "end_turn", {}, "opus"
        self_ = self
        with patch.object(claude_subscription, "SubscriptionClient", side_effect=lambda **_k: FakeCLI()), \
                patch.object(claude_subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}):
            self.assertEqual(command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "prefer", "--no-local-ai-double")), 0)
        self.assertEqual(both, [True, True])
        record = self.record()["local_first"]
        self.assertEqual(record["review"]["status"], "reviewed")
        self.assertIn("ai_page", record)

    def test_engines_read_on_while_the_ai_part_waits_and_progress_counts_finished_pages(self):
        import threading
        from yeone_ocr import claude_subscription
        self.confidence = 20
        self.source = self.root / "book.pdf"
        pages = [Image.new("RGB", (400, 200), "white") for _ in range(3)]
        pages[0].save(self.source, save_all=True, append_images=pages[1:], resolution=300)     # 400x200 px at the run's 300 DPI
        all_read, waited, progress, events, logs = threading.Event(), [], [], [], []
        recognize = self.recognize

        def engines(project, number, **kwargs):
            out = recognize(project, number, **kwargs)
            if number == 3:
                all_read.set()
            return out

        class FakeCLI:
            subscription = True

            def request(self, *, model_name, system, prompt, images, schema):
                waited.append(all_read.wait(10))                       # no answer until the engines have read every page
                data = json.loads(prompt.split("Source DATA (JSON):\n")[1].split("\nReturn JSON")[0])
                return json.dumps({"items": [{"target_id": t["id"], "uncertain": False, "note": "ok", "proposals": []}
                                             for t in data["targets"]]}), True, "end_turn", {}, model_name
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", side_effect=engines), \
                patch.object(claude_subscription, "SubscriptionClient", side_effect=lambda **_k: FakeCLI()), \
                patch.object(claude_subscription, "status", return_value={"usable": True, "plan": "max", "reason": None}), \
                patch.object(cli, "PROGRESS", lambda stage, done, total: progress.append((stage, done, total))), \
                patch.object(cli, "PAGE_EVENT", lambda number, state: events.append((number, state))), \
                patch.object(cli, "log", side_effect=lambda message, *a, **k: logs.append(str(message))):
            rc = command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "off", "--local-ai-pages", "1"))
        self.assertEqual(rc, 0)
        self.assertTrue(waited and all(waited))                         # the engines did not wait for the first answer
        self.assertEqual([p for p in progress if p[0] == "read"], [("read", 1, 3), ("read", 2, 3), ("read", 3, 3)])
        self.assertEqual([state for number, state in events if number == 3], ["ocr", "queued", "ai-review", "done"])
        self.assertTrue(any("엔진은 AI의 답을 기다리지 않고" in line for line in logs))
        for number in (1, 2, 3):
            self.assertEqual(self.record(number)["local_first"]["review"]["status"], "reviewed")

    def test_ctrl_c_while_the_ai_answers_stops_quietly_and_the_next_run_goes_on(self):
        from yeone_ocr import local_first
        text = self.recognized_text = "天地玄黃宇宙洪荒日月盈昃辰宿列張"
        self.level, real, struck = "economy", local_first._AiWorkers.finish, []

        def finish(workers):
            if not struck:
                struck.append(True)
                raise KeyboardInterrupt
            return real(workers)
        with patch.object(local_first._AiWorkers, "finish", finish):
            self.assertEqual(self._double([text])[0], 130)
        self.assertTrue(cli.CANCEL.is_set())                       # requests in flight are told to stop
        cli.CANCEL.clear()
        self.assertEqual(self._double([text])[0], 0)
        self.assertEqual(self._body(self.record()), text)

    def test_missing_key_saves_local_and_pending_review(self):
        self.confidence = 20
        with patch.dict(os.environ, {"OPENAI_API_KEY": ""}):
            self.assertEqual(command(self.args()), 4)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.record()["local_first"]["review"]["status"], "pending")
        self.make_textlayer.assert_called_once()

    def test_disabled_review_has_no_external_call(self):
        self.confidence = 20
        self.assertEqual(command(self.args("--no-local-ai-review")), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.record()["local_first"]["review"]["reason"], "AI 검증 꺼짐")

    def test_api_failure_keeps_raw_and_builds_local_output(self):
        self.confidence = 20
        self.api_failure = True
        self.assertEqual(command(self.args()), 4)
        rec = self.record()
        self.assertEqual(rec["local_first"]["review"]["status"], "failed")
        self.assertEqual(rec["pass1"]["regions"][0]["paragraphs"][0]["columns"][0]["text"], "天地玄黃")
        self.make_textlayer.assert_called_once()

    def test_disabled_review_preserves_unlocalized_notice_without_api_error(self):
        self.omit_geometry = True
        self.assertEqual(command(self.args("--no-local-ai-review")), 0)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.record()["local_first"]["review"]["status"], "needs-local-review")

    def test_legacy_or_manually_edited_reading_is_preserved(self):
        self.assertEqual(command(self.args()), 0)
        old = self.record()
        old["merged"]["page_note"] = "human correction"
        work = Work(str(self.source), str(self.work), initialize=False)
        work.save_record(1, old)
        self.local_calls.clear()
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(self.local_calls, [])
        self.assertEqual(self.record(), old)

    def test_document_build_disables_extra_context_model(self):
        args = self.args()
        args.pdf_only = False
        with patch.object(cli, "_check_document", return_value=None):
            self.assertEqual(command(args), 0)
        self.assertTrue(self.cmd_build.call_args.args[0].no_context_model)

    def test_total_call_cap_applies_across_pages(self):
        import pymupdf
        self.source = self.root / "two.pdf"
        with pymupdf.open() as document:
            document.new_page(width=96, height=48)
            document.new_page(width=96, height=48)
            document.save(self.source)
        self.confidence = 20
        self.assertEqual(command(self.args("--local-ai-max-calls", "1")), 4)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.record(2)["local_first"]["review"]["status"], "pending")

    def test_failed_review_checkpoint_releases_call_budget_for_next_page(self):
        import pymupdf
        from yeone_ocr import local_first

        self.source = self.root / "review-checkpoint.pdf"
        with pymupdf.open() as document:
            document.new_page(width=96, height=48)
            document.new_page(width=96, height=48)
            document.save(self.source)
        self.confidence = 20
        save_record = local_first._save_record

        def save(project, number, args, work, started, review, **kwargs):
            if number == 1 and review["status"] == "reviewing":
                raise OSError("synthetic review checkpoint failure")
            return save_record(project, number, args, work, started, review, **kwargs)

        with patch.object(local_first, "_save_record", side_effect=save):
            self.assertEqual(command(self.args("--local-ai-max-calls", "1")), 3)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.record(1)["local_first"]["review"]["status"], "local-complete")
        self.assertEqual(self.record(2)["local_first"]["review"]["status"], "reviewed")
        work = Work(str(self.source), str(self.work), initialize=False)
        summary = work.load_state()["local_first_last_run"]
        self.assertEqual(summary["calls"], 1)
        self.assertEqual(summary["failed_pages"], [1])

    def test_multiframe_review_resume_and_changed_cap_never_repeat_paid_calls(self):
        import pymupdf
        self.source = self.root / "two-resume.pdf"
        with pymupdf.open() as document:
            document.new_page(width=96, height=48)
            document.new_page(width=96, height=48)
            document.save(self.source)
        self.confidence = 20
        self.assertEqual(command(self.args("--local-ai-max-calls", "3")), 0)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(command(self.args("--local-ai-max-calls", "3")), 0)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(command(self.args("--local-ai-max-calls", "7")), 0)
        self.assertEqual(len(self.calls), 2)
        for number in (1, 2):
            rec = self.record(number)
            project = ComparisonProject.load(rec["local_first"]["project_path"])
            self.assertEqual(len(project.page(number)["ai_reviews"]), 1)

    def test_relative_source_and_work_paths_resume_without_duplicate_review(self):
        original_cwd = Path.cwd()
        original_source, original_work = self.source, self.work
        self.confidence = 20
        try:
            os.chdir(self.root)
            self.source, self.work = Path("source.png"), Path("work")
            self.assertEqual(command(self.args()), 0)
            self.assertEqual(len(self.calls), 1)
            rec = self.record()
            project = ComparisonProject.load(rec["local_first"]["project_path"])
            self.assertEqual(project.source_path, original_source.resolve())
            self.assertEqual(command(self.args()), 0)
            self.assertEqual(len(self.calls), 1)
            self.assertEqual(len(ComparisonProject.load(project.project_path).page(1)["ai_reviews"]), 1)
        finally:
            os.chdir(original_cwd)
            self.source, self.work = original_source, original_work

    def test_failed_forced_rerecognition_cannot_certify_stale_baseline(self):
        self.assertEqual(command(self.args()), 0)
        before = (self.work / "readings" / "p001.json").read_bytes()
        outcome = {"cancelled": False, "completed": [], "skipped": [],
                   "errors": {"ppocrv6": "synthetic engine failure"}, "selection": {}}
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", return_value=outcome):
            self.assertNotEqual(command(self.args("--force")), 0)
        self.assertEqual((self.work / "readings" / "p001.json").read_bytes(), before)
        self.assertEqual(self.calls, [])

    def test_profile_change_failure_preserves_previous_reading(self):
        self.assertEqual(command(self.args()), 0)
        before = (self.work / "readings" / "p001.json").read_bytes()
        outcome = {"cancelled": False, "completed": [], "skipped": [],
                   "errors": {"ppocrv6": "synthetic unsupported model"}, "selection": {}}
        with patch("yeone_ocr.automatic_ocr.run_automatic_page", return_value=outcome):
            self.assertNotEqual(command(self.args("--force", "--local-profile", "simplified")), 0)
        self.assertEqual((self.work / "readings" / "p001.json").read_bytes(), before)
        self.assertEqual(self.calls, [])

    def test_cancel_after_paid_response_checkpoints_and_resumes_without_resend(self):
        self.confidence = 20
        self.transport_callback = cli.CANCEL.set
        self.assertEqual(command(self.args()), 130)
        self.assertEqual(len(self.calls), 1)
        self.make_textlayer.assert_not_called()
        rec = self.record()
        self.assertEqual(rec["local_first"]["review"]["status"], "cancelled")
        project = ComparisonProject.load(rec["local_first"]["project_path"])
        self.assertEqual(project.page(1)["ai_reviews"][0]["status"], "completed")
        self.assertEqual(project.page(1)["runs"][0]["raw"]["text"], "天地玄黃")
        cli.CANCEL.clear()
        self.transport_callback = None
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(len(self.calls), 1)
        self.make_textlayer.assert_called_once()

    def test_true_blank_local_success_needs_no_api(self):
        self.recognized_text = ""
        self.assertEqual(command(self.args()), 0)
        self.assertEqual(self.calls, [])
        rec = self.record()
        self.assertEqual(rec["pass1"]["regions"], [])
        self.assertEqual(rec["merged"]["regions"], [])
        self.assertEqual(rec["local_first"]["review"]["status"], "no-api-needed")

    def test_source_change_during_transport_blocks_document_output(self):
        self.confidence = 20
        def replace_source():
            with Image.new("RGB", (400, 200), "black") as changed:
                changed.save(self.source)
        self.transport_callback = replace_source
        self.assertNotEqual(command(self.args()), 0)
        self.assertEqual(len(self.calls), 1)
        self.make_textlayer.assert_not_called()
        self.cmd_build.assert_not_called()
        self.assertEqual(self.record()["pass1"]["regions"][0]["paragraphs"][0]["columns"][0]["text"], "天地玄黃")

    def test_review_and_report_display_pending_without_injecting_html(self):
        from yeone_ocr.review_html import make_review
        self.confidence = 20
        command(self.args("--no-local-ai-review"))
        work = Work(str(self.source), str(self.work), initialize=False)
        rec = self.record()
        rec["local_first"]["ai_proposals"] = [{"before": "<script>", "after": "&", "reason": "<bad>", "decision": "pending"}]
        text = Path(make_review(work, [rec])).read_text(encoding="utf-8")
        self.assertIn("로컬 우선", text)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;", text)


if __name__ == "__main__":
    unittest.main()


def test_recording_an_existing_status_does_not_rewrite_the_state_file(tmp_path):
    source = tmp_path / "source.png"
    Image.new("RGB", (40, 20), "white").save(source)
    work = Work(str(source), str(tmp_path / "work"))
    work.set_status(1, "1차 OCR 완료")
    stamp = work.state_path.stat().st_mtime_ns
    with patch.object(Work, "save_state") as save:
        work.set_status(1, "1차 OCR 완료")
        save.assert_not_called()
        work.set_status(1, "판독 확인 필요")
        save.assert_called_once()
    assert work.state_path.stat().st_mtime_ns == stamp


def test_small_files_are_flushed_to_disk_before_they_replace_the_old_file(tmp_path):
    from yeone_ocr.state import write_atomic
    synced = []
    real = os.fsync
    with patch("os.fsync", side_effect=lambda fd: (synced.append(fd), real(fd))):
        write_atomic(tmp_path / "p001.json", "{\"text\": \"天地\"}")
        write_atomic(tmp_path / "raw.bin", b"\x00\x01")
    assert len(synced) == 2
    assert (tmp_path / "p001.json").read_text(encoding="utf-8") == "{\"text\": \"天地\"}"
    assert (tmp_path / "raw.bin").read_bytes() == b"\x00\x01"
