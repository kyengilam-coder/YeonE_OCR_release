"""The order of reading: the plans, then the API keys, then the local engines."""
import json
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from yeone_ocr import api_chain
from yeone_ocr.api_chain import ApiChain


class Refused(Exception):
    def __init__(self, code, text="no"):
        super().__init__(text)
        self.status_code = code


def chain(plan, calls=10, keys=None):
    """plan: {provider: [answer or exception, ...]}; the last one repeats."""
    asked, said = [], []

    def factory(provider, model, key, _calls):
        left = list(plan[provider])

        def request(**kwargs):
            asked.append((provider, key))
            item = left.pop(0) if len(left) > 1 else left[0]
            if isinstance(item, Exception):
                raise item
            return item
        return SimpleNamespace(request=request)
    made = ApiChain(keys or {p: ["k"] for p in plan}, {}, calls, log=said.append, factory=factory, sleep=lambda _s: None)
    return made, asked, said


def ask(made):
    return made.request(model_name="api", system="s", prompt="p", images=[], schema={})


GOOD = ("글", True, "stop", {}, "m")


def test_keys_are_tried_in_the_order_of_the_plans():
    made, asked, _said = chain({"gemini": [GOOD], "openai": [GOOD], "anthropic": [GOOD]})
    assert ask(made) == GOOD and asked == [("anthropic", "k")] and made.left == 9


@pytest.mark.parametrize("error", [Refused(401), Refused(404), Refused(429, "insufficient_quota"), Refused(400, "Your credit balance is too low")])
def test_a_refused_key_is_left_at_once_for_the_rest_of_the_run(error):
    made, asked, said = chain({"anthropic": [error], "openai": [GOOD]})
    assert ask(made) == GOOD and ask(made) == GOOD
    assert [p for p, _k in asked] == ["anthropic", "openai", "openai"] and len(said) == 1 and "ChatGPT" in said[0]


def test_a_busy_service_is_asked_again_and_left_only_after_three_misses():
    made, asked, _said = chain({"anthropic": [Refused(429, "slow down"), GOOD]})
    assert ask(made) == GOOD and len(asked) == 2
    made, asked, said = chain({"anthropic": [Refused(529, "overloaded")], "gemini": [GOOD]}, calls=50)
    for _ in range(5):
        assert ask(made) == GOOD
    assert [p for p, _k in asked].count("anthropic") == 6 and len(said) == 1


def test_a_limit_per_minute_is_waited_for_and_a_limit_per_day_is_not():
    minute = Refused(429, "You exceeded your current quota, please check your plan and billing details. limit: 10 PerMinute")
    made, asked, _said = chain({"gemini": [minute, GOOD]})
    assert ask(made) == GOOD and len(asked) == 2 and made.left
    made, asked, _said = chain({"gemini": [Refused(429, "check your plan and billing details. PerDay"), GOOD]})
    with pytest.raises(Exception):
        ask(made)
    assert len(asked) == 1 and made.left == 0


def test_a_request_waiting_its_turn_is_not_bought_after_the_connection_moved():
    from yeone_ocr.api_chain import NotWanted
    made, asked, _said = chain({"anthropic": [GOOD]})
    with pytest.raises(NotWanted):
        made.request(model_name="api", system="s", prompt="p", images=[], schema={}, wanted=lambda: False)
    assert not asked and made.used == 0


def test_every_round_of_a_run_spends_from_one_budget(monkeypatch):
    import copy
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k" * 20)
    cli = SimpleNamespace(log=lambda _m: None, CANCEL=SimpleNamespace(is_set=lambda: False))
    args = SimpleNamespace(local_ai_api_fallback=True, local_ai_api_calls=2, local_ai_api_model=None, max_calls=0, _api_held=[])
    with patch("yeone_ocr.comparison_ai.ApiTransport", lambda *a, **k: None):
        first = api_chain.from_args(copy.copy(args), cli)
        first.used = 2
        later = api_chain.from_args(copy.copy(args), cli)
    assert later is first and later.left == 0


def test_an_answer_cut_short_is_asked_of_the_next_provider():
    made, _asked, _said = chain({"anthropic": [("", False, "refusal", {}, "m")], "openai": [GOOD]})
    assert ask(made) == GOOD


def test_when_every_key_is_out_nothing_is_left_and_no_key_is_shown():
    from yeone_ocr.claude_subscription import SubscriptionError
    made, asked, said = chain({"anthropic": [Refused(401, "bad key sk-ant-abc123")], "gemini": [Refused(403, "AIzaSyXYZ")]})
    with pytest.raises(SubscriptionError):
        ask(made)
    assert made.left == 0 and "로컬 엔진" in said[-1] and not any("abc123" in s or "SyXYZ" in s for s in said)
    with pytest.raises(SubscriptionError):
        ask(made)
    assert len(asked) == 2


def test_the_budget_of_a_run_is_never_passed():
    from yeone_ocr.claude_subscription import SubscriptionError
    made, asked, _said = chain({"anthropic": [GOOD]}, calls=2)
    ask(made), ask(made)
    with pytest.raises(SubscriptionError, match="상한"):
        ask(made)
    assert len(asked) == 2 and made.left == 0


def test_a_stopped_run_buys_nothing():
    from yeone_ocr.comparison_ai import AIReviewCancelled
    made, asked, _said = chain({"anthropic": [GOOD]})
    made.should_stop = lambda: True
    with pytest.raises(AIReviewCancelled):
        ask(made)
    assert not asked


def test_the_chain_needs_leave_and_a_key(monkeypatch):
    import threading
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    cli = SimpleNamespace(log=print, CANCEL=threading.Event())
    allowed = SimpleNamespace(local_ai_api_fallback=True, local_ai_api_calls=7, local_ai_api_model=["openai=x"], max_calls=0)
    assert api_chain.from_args(allowed, cli) is None
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    assert api_chain.from_args(SimpleNamespace(local_ai_api_fallback=False), cli) is None
    made = api_chain.from_args(allowed, cli)
    assert (made.provider, made.model, made.left) == ("openai", "x", 7)


# ---- a whole run ----

from tests.test_local_first import LocalFirstTests as _Base, _Module      # noqa: E402


class OrderTests(_Base):
    __test__ = True

    def _run(self, *options, usable=("claude",), limited=("claude",), api=GOOD):
        from yeone_ocr import cli, subscriptions
        from yeone_ocr.claude_subscription import SubscriptionError
        from yeone_ocr.local_first import command
        asked, said = [], []
        text = self.CLAUDE

        class Plan:
            subscription = True

            def __init__(self, plan):
                self.plan = plan

            def request(self, **kwargs):
                asked.append(self.plan)
                if self.plan in limited:
                    error = SubscriptionError("usage limit reached")
                    error.kind, error.retry_after = "limit", 9999
                    raise error
                return json.dumps({"lines": [text], "uncertain": []}), True, "end_turn", {}, self.plan

        class Paid:
            def __init__(self, provider, model, key, calls, **_k):
                self.provider, self.model = provider, model

            def request(self, **kwargs):
                asked.append("api:" + self.provider)
                if isinstance(api, Exception):
                    raise api
                return json.dumps({"lines": [text], "uncertain": []}), True, "stop", {"input_tokens": 5}, self.model
        real = subscriptions.module
        env = {"ANTHROPIC_API_KEY": "sk-ant-x", "OPENAI_API_KEY": "sk-x", "GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}
        with patch.dict("os.environ", env), patch("yeone_ocr.comparison_ai.ApiTransport", Paid), \
                patch.object(subscriptions, "status", side_effect=lambda plan, *a, **k: {"usable": plan in usable}), \
                patch.object(subscriptions, "module", side_effect=lambda plan: _Module(real(plan), Plan(plan))), \
                patch.object(cli, "log", side_effect=lambda t, *a, **k: said.append(str(t))):
            code = command(self.args("--local-ai-auth", "subscription", "--local-ai-page", "auto", *options))
        return code, asked, "\n".join(said)

    def test_every_plan_then_the_api(self):
        self.recognized_text = self.CLAUDE
        code, asked, said = self._run("--local-ai-api-fallback", usable=("claude", "chatgpt", "gemini"), limited=("claude", "chatgpt", "gemini"))
        self.assertEqual(asked, ["claude", "chatgpt", "gemini", "api:anthropic"])
        self.assertEqual((code, self._body(self.record()), self.record()["local_first"]["review"]["status"]), (0, self.CLAUDE, "reviewed"))
        self.assertIn("요금 청구", said)

    def test_no_plan_at_all_goes_straight_to_the_api_once_a_page(self):
        self.recognized_text = self.CLAUDE
        code, asked, _said = self._run("--local-ai-api-fallback", usable=())
        self.assertEqual((code, asked), (0, ["api:anthropic"]))
        self.assertTrue(self.record()["local_first"]["ai_page"]["by_api"])

    def test_when_the_api_fails_too_the_local_engine_is_the_text(self):
        self.recognized_text = self.CLAUDE.replace("天", "大")
        code, asked, said = self._run("--local-ai-api-fallback", api=Refused(401))
        self.assertEqual(asked, ["claude", "api:anthropic", "api:openai"])
        self.assertIn(code, (0, 3, 4))
        self.assertEqual(self._body(self.record()), self.recognized_text)
        self.assertIn("로컬 엔진", said)

    def test_without_leave_no_key_is_touched(self):
        self.recognized_text = self.CLAUDE
        _code, asked, _said = self._run()
        self.assertEqual(asked, ["claude"])


for _name in [n for n in dir(_Base) if n.startswith("test_")]:             # the base class runs its own
    setattr(OrderTests, _name, None)
del _Base


# ---- changing the reader while it runs ----

def _session(plan="claude", **kwargs):
    from yeone_ocr import subscriptions
    made = subscriptions.Session(plan, log=lambda _m: None, factory=lambda p: SimpleNamespace(
        request=lambda **_k: (p, True, "end_turn", {}, p)), **kwargs)
    return made


@pytest.fixture
def usable():
    from yeone_ocr import subscriptions
    subscriptions.reset_exhausted(); subscriptions.chosen(None)
    with patch.object(subscriptions, "status", side_effect=lambda plan, *a, **k: {"usable": plan != "gemini", "reason": ""}):
        yield subscriptions
    subscriptions.deactivate(); subscriptions.reset_exhausted(); subscriptions.chosen(None)


def test_a_run_moves_between_a_plan_the_api_and_the_local_engines(usable):
    from yeone_ocr.claude_subscription import SubscriptionError
    api, _asked, _said = chain({"openai": [("api", True, "stop", {}, "m")]})
    session = _session(api=api)
    usable.activate(session)
    assert usable.state()["targets"] == ["chatgpt", "gemini", "api", "local"]
    assert "로컬 엔진" in usable.switch("local") and not session.available and usable.chosen() == "local"
    assert usable.state()["label"] == "로컬 엔진" and usable.state()["targets"] == ["claude", "chatgpt", "gemini", "api"]
    with pytest.raises(SubscriptionError):
        ask(session)
    usable.switch("claude")                                     # the plan it left is not held against it
    assert session.available and ask(session)[0] == "claude" and usable.chosen() == "claude"
    usable.switch("api")
    assert ask(session)[0] == "api" and usable.state()["targets"] == ["claude", "chatgpt", "gemini", "local"]
    usable.switch("local"); usable.switch("api")
    assert ask(session)[0] == "api"
    usable.switch("chatgpt", after_pending=True, subscription_only=True)
    assert ask(session)[0] == "chatgpt"


def test_keys_kept_from_automatic_use_can_be_chosen_by_hand(usable):
    session = _session()
    usable.activate(session)
    session.spare, asked, _said = chain({"openai": [("api", True, "stop", {}, "m")]})
    assert "api" in usable.state()["targets"] and usable.state()["next"] != "api" and not asked
    usable.switch("api")
    assert ask(session)[0] == "api"


def test_every_connection_of_a_split_run_goes_local_and_comes_back(usable):
    first, second = _session("claude"), _session("chatgpt")
    usable.activate(first, [first, second])
    usable.switch("local")
    assert first.local and second.local
    usable.switch("claude")
    assert not first.local and not second.local and second.available


def test_a_request_waiting_when_the_person_goes_local_is_not_sent_elsewhere(usable):
    from yeone_ocr.claude_subscription import SubscriptionError
    session = _session()

    def slow(**_k):
        session.switch("local")
        raise TimeoutError("stopped")
    session._factory = lambda _plan: SimpleNamespace(request=slow)
    with pytest.raises(SubscriptionError, match="로컬"):
        ask(session)


def test_when_the_chosen_api_gives_out_the_plan_is_read_with_again(usable):
    api, asked, _said = chain({"openai": [Refused(401, "invalid api key")]})
    session = _session(api=api)
    usable.activate(session)
    usable.switch("api")
    assert ask(session)[0] == "claude" and session.available and len(asked) == 1 and usable.chosen() is None


def test_a_plan_left_by_hand_comes_before_paid_reading(usable):
    from yeone_ocr.claude_subscription import SubscriptionError
    api, asked, _said = chain({"openai": [GOOD]})
    session = _session(api=api)
    usable.activate(session)
    usable.switch("chatgpt")

    def limit(**_k):
        error = SubscriptionError("limit"); error.kind = "limit"
        raise error
    session._client = SimpleNamespace(request=limit)
    assert ask(session)[0] == "claude" and not asked


def test_leaving_the_api_stops_the_requests_that_wait_their_turn(usable):
    import threading
    sent, gate, three = [], threading.Event(), threading.Semaphore(0)

    def request(**_k):
        sent.append(1); three.release(); gate.wait(10)
        return GOOD
    api = ApiChain({"openai": ["k"]}, {}, 50, log=lambda _m: None, factory=lambda *_a: SimpleNamespace(request=request))
    session = _session(None, api=api)
    session._stay = True
    usable.activate(session)

    def one():
        try:
            ask(session)
        except Exception:
            pass
    threads = [threading.Thread(target=one, daemon=True) for _ in range(8)]
    for t in threads:
        t.start()
    for _ in range(api_chain.TOGETHER):
        assert three.acquire(timeout=10)
    usable.switch("local")
    gate.set()
    for t in threads:
        t.join(10)
    assert not any(t.is_alive() for t in threads) and len(sent) == api_chain.TOGETHER == api.used


def test_a_later_round_keeps_what_the_person_chose(usable):
    first = _session()
    usable.activate(first)
    usable.switch("chatgpt")
    later = _session()
    later.keep_choice()
    assert later.plan == "chatgpt" and later._stay
    usable.switch("local")
    later = _session()
    later.keep_choice()
    assert not later.available


def test_two_connections_that_fail_together_do_not_wait_for_each_other(usable):
    import threading
    from yeone_ocr.claude_subscription import SubscriptionError
    both = threading.Barrier(2, timeout=5)

    def limit(**_k):
        both.wait()
        error = SubscriptionError("limit"); error.kind = "limit"
        raise error
    team = [_session("claude"), _session("chatgpt")]
    for member in team:
        member._client = SimpleNamespace(request=limit)
    seen = []
    with patch.object(usable, "ON_CHANGE", seen.append):
        usable.activate(team[0], team)

        def one(member):
            try:
                ask(member)
            except (SubscriptionError, threading.BrokenBarrierError):
                pass
        threads = [threading.Thread(target=one, args=(m,), daemon=True) for m in team]
        for t in threads:
            t.start()
        for t in threads:
            t.join(20)
    assert not any(t.is_alive() for t in threads) and seen


@pytest.mark.parametrize("policy", ["wait", "provisional"])
def test_waiting_for_claude_never_buys_an_answer(policy):
    from yeone_ocr import local_first, subscriptions
    made, cli = [], SimpleNamespace(log=lambda _m: None, CANCEL=SimpleNamespace(is_set=lambda: False))
    args = SimpleNamespace(local_ai_page="prefer", local_ai_limit=policy, local_ai_level="economy", local_ai_plan="claude", local_ai_double=True, mode="mixed",
                           local_ai_api_fallback=True)
    keep = subscriptions.Session

    def session(*a, **k):
        made.append(keep(*a, **k))
        raise RuntimeError("enough")
    with patch.object(subscriptions, "pick", return_value=("claude", "")), patch.object(subscriptions, "Session", session), \
            pytest.raises(RuntimeError):
        local_first._ai_page_reader(args, None, None, cli, api=object())
    assert made[0].alone and made[0].api is None
