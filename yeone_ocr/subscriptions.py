"""Which signed-in AI plan reads and reviews: Claude (Claude Code), ChatGPT (Codex CLI) or Gemini (Gemini CLI).

Every plan follows the same rule: this program only starts the provider's own, unmodified command-line
program, which the person signed in to with their own account; it never reads, stores or relays a
token, and usage counts against that person's plan limits (no per-call API charge). Personal use only.

Plan choice: --local-ai-plan or YEONE_OCR_AI_PLAN = auto (default) | claude | chatgpt | gemini.
auto takes the first plan that is installed and signed in, in the order Claude, ChatGPT,
Claude (the user's choice, 2026-11: a run on one plan uses the Google account first); a named plan is tried first, then the
others. Only a review left on auto without an API key looks at that provider's own plan first.

During a run (Session): when a plan stops working — usage limit reached, sign-in expired, CLI
missing — the same request goes to the next signed-in plan; when none is left, to the API key
(comparison_ai.ApiTransport, within the run's API call cap); without a key, AI work stops and the
review targets stay saved. A plan at its limit rests until the limit resets (the time its program
gives, else LIMIT_REST_SECONDS) and is used again after that; a temporary failure (server trouble,
network) is tried again on the same plan first, and then rests the plan for a short while only.
"""
from __future__ import annotations

import importlib
from contextlib import contextmanager, ExitStack
import os
import signal
import subprocess
import sys
import threading
import time

PLANS = ("claude", "chatgpt", "gemini")      # the automatic order, as the user set it: Claude → ChatGPT → Google (Antigravity)
PLAN_CHOICES = ("auto",) + PLANS
NAMES = {"claude": "Claude", "chatgpt": "ChatGPT", "gemini": "Gemini"}
PROGRAMS = {"claude": "Claude Code", "chatgpt": "Codex CLI", "gemini": "Gemini CLI"}
PROVIDERS = {"claude": "anthropic", "chatgpt": "openai", "gemini": "gemini"}
_MODULES = {"claude": "claude_subscription", "chatgpt": "chatgpt_subscription", "gemini": "gemini_subscription"}
KEYS = {"claude": "claude-subscription", "chatgpt": "chatgpt-subscription", "gemini": "gemini-subscription"}
# A completed answer's finish reason as each provider writes it; review records are checked against these.
FINISHED = {"anthropic": "end_turn", "openai": "completed", "gemini": "STOP"}


def module(plan: str):
    """The plan's transport module. Gemini: Antigravity CLI (agy) when it is installed — Google stopped
    serving personal accounts through Gemini CLI on 2026-06-18 — else Gemini CLI as before.
    YEONE_OCR_GEMINI_TRANSPORT=gemini-cli keeps Gemini CLI (an enterprise Code Assist licence)."""
    if plan == "gemini" and os.environ.get("YEONE_OCR_GEMINI_TRANSPORT", "").strip().lower() != "gemini-cli":
        antigravity = importlib.import_module(".antigravity_subscription", __package__)
        if antigravity.find_cli():
            return antigravity
        gemini = importlib.import_module(".gemini_subscription", __package__)
        return gemini if gemini.find_cli() else antigravity   # neither installed: point at agy, not the closed CLI
    return importlib.import_module(f".{_MODULES[plan]}", __package__)


def program(plan: str) -> str:
    """The program this PC runs for the plan (Gemini: Antigravity CLI or Gemini CLI)."""
    return getattr(module(plan), "PROGRAM", PROGRAMS[plan])


def plan_choice(requested: str | None = None) -> str:
    value = (requested or os.environ.get("YEONE_OCR_AI_PLAN", "") or "auto").strip().lower()
    return value if value in PLAN_CHOICES else "auto"


def plan_for_provider(provider: str | None) -> str | None:
    return next((plan for plan, name in PROVIDERS.items() if name == provider), None)


def plan_for_key(key) -> str | None:
    return next((plan for plan, value in KEYS.items() if value == key), None)


def status(plan: str, refresh: bool = False, runner=subprocess.run) -> dict:
    return module(plan).status(refresh=refresh, runner=runner)


def reset_status_cache() -> None:
    for plan in PLANS:
        module(plan).reset_status_cache()


# Plans out of use in this run: until a time (a limit that resets, a short rest after a temporary
# failure) or for the whole run (sign-in, missing program, the user's own switch).
RETRY_WAITS = (3.0, 10.0)        # a temporary failure: the same plan again, after these waits
REST_SECONDS = 600.0             # still failing: the plan rests this long (twice as long each further time)
LIMIT_REST_SECONDS = 1800.0      # a limit whose program does not say when it resets: looked at again after this
MAX_REST_SECONDS = 6 * 3600.0
CHATGPT_QUOTA_INTERVAL = 60.0
_exhausted: dict[str, dict] = {}
_rests: dict[str, int] = {}      # how many times a plan has rested in this run
_exhausted_lock = threading.Lock()
_clock = time.monotonic


LEFT = "사용자가 넘김"


def mark_exhausted(plan: str, reason: str, seconds: float | None = None, *, kind=None) -> None:
    """Take a plan out of use: for `seconds`, or (None) for the rest of the run."""
    with _exhausted_lock:
        _exhausted[plan] = {"reason": reason, "until": None if seconds is None else _clock() + seconds, "kind": kind}


def _current() -> dict:
    now = _clock()
    for plan in [plan for plan, item in _exhausted.items() if item["until"] is not None and item["until"] <= now]:
        del _exhausted[plan]
    return _exhausted


def exhausted() -> dict:
    """{plan: reason} of the plans out of use now (a rest that is over no longer counts)."""
    with _exhausted_lock:
        return {plan: item["reason"] for plan, item in _current().items()}


def _release_left() -> None:
    """Plans the person moved away from by hand are usable again: before money is spent, and before giving up."""
    with _exhausted_lock:
        for plan in [plan for plan, item in _exhausted.items() if item["reason"] == LEFT]:
            del _exhausted[plan]


def resting() -> list:
    """For the window: [{"plan", "reason", "minutes" (None: for the rest of the run)}]."""
    with _exhausted_lock:
        now = _clock()
        return [{"plan": plan, "reason": item["reason"],
                 "minutes": None if item["until"] is None else max(1, round((item["until"] - now) / 60))}
                for plan, item in _current().items()]


def rest_left(plan: str) -> float | None:
    """Seconds until a resting plan is tried again; None when it is in use or out for the whole run."""
    with _exhausted_lock:
        item = _current().get(plan)
        return item["until"] - _clock() if item and item["until"] is not None else None


def release(plan: str) -> None:
    with _exhausted_lock:
        _exhausted.pop(plan, None)


def reset_exhausted() -> None:
    with _exhausted_lock:
        _exhausted.clear()
        _rests.clear()


def _chatgpt_quota_rest():
    with _exhausted_lock:
        item = _current().get("chatgpt")
        return item if item and item["kind"] == "limit" else None


def watch_chatgpt_quota(stop, recovered, should_stop):
    """Only a confirmed balance can end an active ChatGPT quota rest early."""
    while not stop.wait(CHATGPT_QUOTA_INTERVAL) and not should_stop():
        item = _chatgpt_quota_rest()
        if item is None or not module("chatgpt").quota_available(stop=stop) or should_stop():
            continue
        with _exhausted_lock:
            # A manual switch, a new error or a new run may have replaced it during the query.
            if stop.is_set() or _current().get("chatgpt") is not item:
                continue
            del _exhausted["chatgpt"]
            _rests.pop("chatgpt", None)
        recovered()
        if _active is not None:
            _notify(_active)


def _rest_seconds(plan: str, kind: str, retry_after) -> float | None:
    """How long a failed plan stays out: None (account problems) = the rest of the run."""
    if kind not in ("limit", "temporary"):
        return None
    with _exhausted_lock:
        count = _rests[plan] = _rests.get(plan, 0) + 1
    if kind == "limit" and retry_after:
        return float(retry_after)
    base = LIMIT_REST_SECONDS if kind == "limit" else REST_SECONDS
    return min(base * 2 ** (count - 1), MAX_REST_SECONDS)


def _minutes(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes // 60}시간 {minutes % 60}분" if minutes >= 60 else f"{minutes}분"


def order(requested: str | None = None, prefer: str | None = None) -> list:
    """Plans in the order they are tried: the named plan (or `prefer`, a provider or a plan), then
    Claude, ChatGPT, Google (Antigravity)."""
    choice = plan_choice(requested)
    first = choice if choice != "auto" else (prefer if prefer in PLANS else plan_for_provider(prefer))
    return ([first] if first else []) + [plan for plan in PLANS if plan != first]


def pick(requested: str | None = None, prefer: str | None = None, runner=subprocess.run):
    """(plan or None, reason): the first plan in order() that is installed, signed in and has not failed
    in this run. A named plan is the first choice, not the only one. The reason explains why none was usable."""
    reasons = []
    failed = exhausted()
    for plan in order(requested, prefer):
        if plan in failed:
            reasons.append(f"{NAMES[plan]}: 이번 실행에서 쓸 수 없게 됨({failed[plan]})")
            continue
        state = status(plan, runner=runner)
        if state["usable"]:
            return plan, ""
        if state.get("installed"):
            reasons.append(f"{NAMES[plan]}: {state.get('reason') or ''}")
    if not reasons:
        reasons.append("Claude Code, Codex CLI, Antigravity CLI(Gemini) 중 설치된 것이 없습니다.")
    return None, " / ".join(reasons)


def note(plan: str) -> str:
    state = status(plan)
    return (f"AI 검증: {NAMES[plan]} 구독({state.get('plan') or '요금제'}) · {program(plan)} 실행 · "
            "API 요금 없음(구독 사용량에서 차감)")


def choose(requested_mode: str | None, provider: str, api_key: str, plan: str | None = None, runner=subprocess.run):
    """(plan or None, message). subscription: a usable plan; api: never; auto: only without an API key
    for the provider, and then that provider's own plan first."""
    from .claude_subscription import auth_mode
    mode = auth_mode(requested_mode)
    if mode == "api" or (mode == "auto" and api_key):
        return None, ""
    # auto without a key: that provider's own plan first; subscription: the fixed order (Claude first).
    chosen, reason = pick(plan, prefer=provider if mode == "auto" else None, runner=runner)
    if chosen:
        return chosen, note(chosen)
    return None, ("구독 계정으로 검증할 수 없습니다: " + reason) if mode == "subscription" else ""


def model(plan: str, requested: str | None = None) -> str:
    """The model name to record and pass on; the CLI's own default has a label (codex-default, gemini-cli-auto)."""
    return module(plan).label(module(plan).model(requested))


def label(plan: str, model_name: str) -> str:
    return module(plan).label(model_name)


def accepts_model(plan: str, name: str | None) -> bool:
    """Whether an explicitly chosen model name belongs to this plan's provider."""
    name = (name or "").strip().lower()
    if not name:
        return False
    if plan == "claude":
        return name.startswith("claude") or name in ("opus", "sonnet", "haiku", "fable")
    if plan == "chatgpt":
        return name.startswith(("gpt", "codex", "o1", "o3", "o4"))
    if module("gemini").__name__.endswith("antigravity_subscription"):
        # The run's Gemini model is an API model name (gemini-3.1-pro-preview …); agy has its own model list
        # and fails a run on a model it does not know. It chooses for the account (YEONE_OCR_AGY_MODEL names one).
        return False
    return name.startswith("gemini")


def client(plan: str):
    return module(plan).SubscriptionClient()


MAX_REQUEST_ROUNDS = 100                   # switches + retries one request may go through


def _kind(exc):
    """A CLI that did not answer in time (TimeoutError from the adapters) is a temporary failure:
    retried, then the next plan or the API key, like any other temporary error."""
    return getattr(exc, "kind", "temporary" if isinstance(exc, TimeoutError) else "account")


class Session:
    """One run's AI connection, shared by page reading and review; the client both of them call.

    The chosen plan first; when it raises SubscriptionError (usage limit, sign-in expired, CLI
    missing) the request is sent again to the next usable plan, and when none is left to `api`
    (an ApiTransport, or None to stop). switch() does the same on the user's request (the GUI's
    [읽는 계정 바꾸기]): it stops the CLI that is answering now and the interrupted request goes
    to the chosen plan, or to the next one in order."""

    subscription = True
    local = False                        # the person chose the local engines: nothing is asked until they choose again
    spare = None                         # API keys that may be used only when the person chooses them (automatic use is off)

    def __init__(self, plan, requested=None, *, api=None, log=print, factory=None, record_provider=None,
                 should_stop=None, sleep=time.sleep, gemini_model=None, alone=False):
        self.gemini_model = gemini_model
        self._flukes = 0                 # alone: requests in a row that failed for no lasting reason
        self.alone = alone               # never moves to another plan by itself: the caller decides what to do then
        self.first = self.plan = plan
        self.should_stop = should_stop or (lambda: False)
        self._stay = False
        self._changed = False            # told to the window once the lock is free
        self._sleep = sleep
        # The provider the review records name (the run's plan settings); answers from another provider
        # report their finish reason in its terms. Split runs give every plan's session the run's provider.
        self.record_provider = record_provider or PROVIDERS[plan or "claude"]     # no plan: the API keys from the start
        self.requested = requested
        self.api = api
        self.log = log
        self._factory = factory or (lambda name: module(name).SubscriptionClient(runner=self._run))
        self._client = None
        self._lock = threading.RLock()
        self._request_gate = threading.Condition()
        self._requests_active = 0
        self._requests_paused = False
        self._procs = set()
        self.reason = ""
        self.switches = []

    @property
    def available(self) -> bool:
        if self.local:
            return False
        if self.plan is None:
            self._come_back()                       # a plan whose rest is over makes the connection usable again
        return self.plan is not None or self._api_left()

    def ready_for_page(self, *, split):
        if split and self.first == "chatgpt" and not self._stay and _chatgpt_quota_rest() is not None:
            return False
        return self.available

    def prepare_page(self, *, split):
        if self.first == "chatgpt" or not split:
            self._come_back(prefer_chatgpt=not split)

    def _api_left(self) -> bool:
        return self.api is not None and self.api.left > 0

    def _api_offered(self) -> bool:
        return self._api_left() or self.spare is not None and self.spare.left > 0

    @property
    def transport(self) -> str:
        if self.plan is not None:
            return module(self.plan).TRANSPORT
        return getattr(self.api, "transport", "none")

    @property
    def provider(self) -> str | None:
        return PROVIDERS[self.plan] if self.plan else getattr(self.api, "provider", None)

    def describe(self) -> str:
        if self.local:
            return "로컬 엔진(AI 사용 안 함)"
        if self.plan:
            return f"{NAMES[self.plan]} 구독"
        if self.api is not None:
            return f"API 키({self.api.provider} · {self.api.model}, 남은 호출 {self.api.left}회)"
        return "없음"

    def short(self) -> str:
        """For the window's one line: the plan, or the API key's provider and calls left."""
        if self.local:
            return "로컬 엔진"
        if self.plan:
            return f"{NAMES[self.plan]} 구독"
        return f"API 키 · {self.api.provider} · 남은 {self.api.left}회" if self.api is not None else "없음"

    def stop_reason(self) -> str:
        """Why AI work stopped (available is False), in words a person can act on."""
        if self.local:
            return "사용자가 로컬 엔진으로 바꿈 — AI를 다시 고르거나 다음에 이어서 실행하면 AI가 읽습니다"
        if self.api is None:
            return "사용 가능한 구독 계정 없음 — Gemini 모델·한도를 확인하거나 구독에 다시 로그인하세요. 미완료 검증은 보존하며 남은 쪽은 로컬 엔진의 글을 씁니다"
        spent = f"이번 실행의 API 호출 상한 {self.api.calls}회에 닿음" if getattr(self.api, "used", 0) >= self.api.calls else "API가 모두 거절되거나 응답하지 않음"
        return (f"구독 계정과 API를 더 쓸 수 없음({spent}) — 로컬 엔진의 글을 씁니다. "
                "구독 한도가 풀린 뒤 다시 실행하면 이어서 읽습니다")

    def state(self) -> dict:
        """For the GUI: what is connected now and where [읽는 계정 바꾸기] can go."""
        available = self.available                    # may tell the window, so not while the lock is held
        with self._lock:
            targets = [plan for plan in PLANS if plan != self.plan]
            if (self.plan is not None or self.local) and self._api_offered():
                targets.append("api")
            if not self.local:
                targets.append("local")
            return {"plan": self.plan, "local": self.local, "label": self.short(), "detail": self.describe(), "available": available,
                    "targets": targets, "next": self._next_auto()}

    def _next_auto(self):
        """Where an automatic switch would go now: a plan, "api" or None (no status calls: cached)."""
        failed = exhausted()
        for plan in order(self.requested):
            if plan != self.plan and plan not in failed and status(plan)["usable"]:
                return plan
        return "api" if self.plan is not None and self._api_left() else None

    # ---- requests ----
    def request(self, *, model_name, system, prompt, images, schema, effort=None):
        from .comparison_ai import _cancel

        with self._request_gate:
            while self._requests_paused and not self.should_stop():
                self._request_gate.wait(.1)
            _cancel(self.should_stop)
            self._requests_active += 1
        try:
            return self._request(model_name=model_name, system=system, prompt=prompt, images=images, schema=schema,
                                 effort=effort)
        finally:
            with self._request_gate:
                self._requests_active -= 1
                self._request_gate.notify_all()

    @contextmanager
    def pause_requests(self):
        with self._request_gate:
            self._requests_paused = True
        try:
            yield
        finally:
            with self._request_gate:
                self._requests_paused = False
                self._request_gate.notify_all()

    def wait_for_requests(self):
        with self._request_gate:
            while self._requests_active and not self.should_stop():
                self._request_gate.wait(.1)

    def _request(self, *, model_name, system, prompt, images, schema, effort=None):
        from .claude_subscription import RequestRejected, SubscriptionError
        attempts, rested = 0, []                 # this request: tries on the plan in use, plans it sent to rest
        timed_out, last_timeout = set(), None    # plans that did not answer this request in time
        rounds, last_error = 0, None
        def stopped_after_a_failure():
            # Once this request has failed somewhere, [중지] ends it: no retry, no other plan, no paid API call.
            return last_error is not None and self.should_stop()
        while True:
            if self._changed:
                self._changed = False
                _notify(self)
            rounds += 1
            if rounds > MAX_REQUEST_ROUNDS:            # a safety stop: never spin on switches without sending
                raise SubscriptionError("구독 계정 전환이 반복되어 이 요청을 멈춥니다. 구독 상태를 확인하세요.")
            if stopped_after_a_failure():
                raise last_error
            if self.local:
                raise SubscriptionError(self.stop_reason())
            self._come_back(avoid=timed_out)
            with self._lock:
                plan, current = self.plan, self._client
                if plan is not None and plan in timed_out:
                    # Back on a plan that already timed out on this very request (its rest ended meanwhile):
                    # the connection moves to the API key instead of waiting through every plan again. It is a
                    # real switch, so the record names the API transport; the plan comes back after its rest.
                    if self.should_stop():
                        raise last_timeout
                    failed = exhausted()
                    untried = None if self.alone else next((other for other in order(self.requested) if other not in timed_out
                                    and other not in failed and status(other)["usable"]), None)
                    if untried is not None:            # a plan this request has not tried yet comes first
                        self.switches.append({"from": plan, "to": untried, "reason": str(last_timeout), "by": "temporary"})
                        self.log(f"  {NAMES[plan]} 구독이 이 요청에 이미 응답하지 못했습니다 — {NAMES[untried]} 구독으로 보냅니다.")
                        self.plan, self._client = untried, None
                        continue
                    if self.api is None:
                        raise last_timeout
                    self.switches.append({"from": plan, "to": "api", "reason": str(last_timeout), "by": "temporary"})
                    self.log(f"  {NAMES[plan]} 구독이 이 요청에 이미 응답하지 못했습니다 — API 키({self.api.provider} · "
                             f"모델 {self.api.model})로 보냅니다.")
                    self.plan, self._client = None, None
                    plan = current = None
                if plan is not None and current is None:
                    try:
                        current = self._client = self._factory(plan)
                        if getattr(current, 'automatic_gemini_models', False) is True:
                            current.log = self.log
                            current.should_stop = self.should_stop
                    except SubscriptionError as exc:
                        last_error = exc
                        self._fail(plan, exc)
                        continue
            if stopped_after_a_failure():                # stopped while the client was being made
                raise last_error
            if plan is None:
                if self.api is None:
                    raise SubscriptionError(self.reason or "쓸 수 있는 구독 계정도 API 키도 없습니다.")
                from .api_chain import ApiChain, NotWanted
                wanted = {"wanted": lambda: self.plan is None and not self.local} if isinstance(self.api, ApiChain) else {}
                try:
                    return self._as_first(self.api.request(model_name=model_name, system=system, prompt=prompt,
                                                           images=images, schema=schema, **wanted), None)
                except NotWanted:
                    continue                              # moved to a plan or to the local engines while it waited
                except SubscriptionError:
                    if self.should_stop() or not self._out_of_api():
                        raise
                    continue                              # no key answers any more, but a plan can
                finally:
                    _notify(self)                         # the window shows the calls left
            name = model_name if plan == self.first and accepts_model(plan, model_name) else model(plan)
            if plan == "gemini" and self.gemini_model:
                name = self.gemini_model
            try:
                answer = self._as_first(current.request(model_name=name, system=system, prompt=prompt,
                                                        images=images, schema=schema,
                                                        **({"effort": effort} if effort and plan == "claude" else {})), plan)
                self._flukes = 0
                return answer
            except Exception as exc:
                last_error = exc
                wait = None
                with self._lock:
                    if self.plan != plan or self._client is not current:
                        if self.should_stop():
                            raise                     # stopped meanwhile: do not send it again anywhere
                        continue                      # switched while it ran (by the user or another caller): send again
                    if not isinstance(exc, (SubscriptionError, TimeoutError)) or isinstance(exc, RequestRejected):
                        raise                         # this request's own problem: another plan would refuse it too
                    if isinstance(exc, TimeoutError):
                        if self.should_stop():
                            raise                     # stopped while it waited: no other plan, no paid call
                        # The whole timeout was already waited: no second try on the same plan, on to the next.
                        timed_out.add(plan)
                        last_timeout = exc
                    elif _kind(exc) == "temporary":
                        if self.should_stop():
                            raise
                        if attempts < len(RETRY_WAITS):
                            wait = RETRY_WAITS[attempts]
                            attempts += 1
                        elif rested:
                            # The same request failed on a second plan as well: the request, not the plans.
                            for other in rested:
                                release(other)
                            raise
                        else:
                            rested.append(plan)
                            attempts = 0
                    if wait is None and self.alone and not self._flukes and _kind(exc) == "temporary":
                        self._flukes = 1              # one page that fails must not send the pages after it elsewhere
                        raise
                    if wait is None:
                        self._fail(plan, exc)
                if wait is not None:
                    self.log(f"  {NAMES[plan]} 구독: 일시 오류로 {wait:.0f}초 뒤 다시 보냅니다({attempts}/{len(RETRY_WAITS)}) — {str(exc)[:200]}")
                    self._pause(wait)

    def _pause(self, seconds):
        end = _clock() + seconds
        while not self.should_stop():
            left = end - _clock()
            if left <= 0:
                break
            self._sleep(min(0.5, left))

    def _out_of_api(self) -> bool:
        """The API keys the person chose are used up or refused: True when a plan took over."""
        if self._api_left():
            return False
        self._come_back()
        return self.plan is not None

    def _come_back(self, avoid=(), *, prefer_chatgpt=False):
        """Back to the plan this connection started with once its rest is over (a limit that reset, a
        temporary failure), or from the API key to any plan that can be used again."""
        with self._lock:
            if self._stay and self.plan is None and not self.local and not self._api_left():
                self._stay = False                    # the API the person chose has nothing left to give
                _release_left()
                chosen(None)
            if self.local or self.plan is not None and self.plan == self.first or self._stay:
                return
            failed = exhausted()
            target = None
            if self.first is not None and self.first not in failed and self.first not in avoid and status(self.first)["usable"]:
                target = self.first
            elif (prefer_chatgpt and self.first == "gemini" and self.plan == "claude"
                  and "chatgpt" not in failed and "chatgpt" not in avoid and status("chatgpt")["usable"]):
                target = "chatgpt"
            elif self.plan is None and not self.alone:
                target = next((plan for plan in order(self.requested)
                               if plan not in failed and plan not in avoid and status(plan)["usable"]), None)
            if target is None or target == self.plan or target in avoid:
                return                                # not to a plan that already timed out on this request
            before = self.describe()
            self.plan, self._client, self.reason = target, None, ""
            reason = "구독 대기 해제" if target == "chatgpt" else "쉬는 시간이 지남"
            self.switches.append({"from": before, "to": target, "reason": reason, "by": "rest"})
            self.log(f"  {NAMES[target]} 구독을 다시 씁니다({reason}) — {before}에서 돌아옵니다.")
        _notify(self)

    def _as_first(self, result, plan):
        """A completed answer from another provider is recorded under the first plan's provider
        (the review record and its checks name that one); the actual model and transport stay in
        the metadata. `plan` is the one that answered (None: the API key) — the connection may have
        moved on while this request was out, when another request of it failed."""
        text, complete, finish, tokens, actual = result
        answered = PROVIDERS[plan] if plan is not None else None     # (any of the API keys)
        if complete and answered != self.record_provider:
            finish = FINISHED[self.record_provider]
        return text, complete, finish, tokens, actual

    def _fail(self, plan, exc):
        kind = _kind(exc)
        if self._stay:                                 # the plan the person moved to stopped too: back to the usual order
            self._stay = False
            chosen(None)
        seconds = _rest_seconds(plan, kind, getattr(exc, "retry_after", None))
        mark_exhausted(plan, str(exc), seconds, kind=kind)
        again = (f" {NAMES[plan]} 구독은 약 {_minutes(seconds)} 뒤 다시 씁니다." if seconds is not None
                 else f" {NAMES[plan]} 구독은 이번 실행에서 다시 쓰지 않습니다.")
        self._client = None
        following = None if self.alone else pick(self.requested)[0]
        if following is None and not self.alone and self._api_left():
            _release_left()
            following = pick(self.requested)[0]
        self.switches.append({"from": plan, "to": following or ("api" if self.api is not None else None),
                              "reason": str(exc), "by": kind})
        if following:
            self.plan = following
            self.log(f"  {NAMES[plan]} 구독을 더 쓸 수 없습니다 — {exc} → {NAMES[following]} 구독으로 넘어갑니다.{again}")
        else:
            self.plan = None
            if self.api is not None:
                self.log(f"  {NAMES[plan]} 구독을 더 쓸 수 없고({exc}) 쓸 수 있는 다른 구독 계정이 없어 "
                         f"API 키({self.api.provider} · 모델 {self.api.model})로 넘어갑니다. 이번 실행 API 호출 최대 {self.api.left}회.{again}")
            else:
                if self.alone:
                    self.reason = f"{NAMES[plan]} 구독을 지금 쓸 수 없습니다: {exc}"
                    self.log(f"  {self.reason}.{again}")
                else:
                    self.reason = f"{NAMES[plan]} 구독을 더 쓸 수 없고 다른 구독 계정도 API 키도 없습니다: {exc}"
                    self.log(f"  {self.reason} — AI 판독·검증을 멈추고 검증 대상은 저장합니다.{again}")
        self._changed = True                           # not here: the lock is held, and the window asks the other connections

    def keep_choice(self) -> None:
        """What the person chose earlier in this run holds for its later rounds too."""
        choice = chosen()
        if choice == "local":
            self.local = True
        elif choice == "api" and self._api_offered():
            if not self._api_left():
                self.api = self.spare
            self.plan, self._stay = None, True
        elif choice in PLANS and choice not in exhausted() and status(choice)["usable"]:
            self.plan, self._stay = choice, True

    # ---- the user's [읽는 계정 바꾸기] ----
    def switch(self, target=None, *, subscription_only=False) -> str:
        """Stop the plan in use and connect to `target` (a plan, "api", or "local" for no AI at all); None, or a target that
        cannot be used, takes the next one in order. Returns what happened, for the window."""
        if target in ("api", "local"):
            subscription_only = False
        with self._lock:
            old, was_local, before = self.plan, self.local, self.describe()
            if target == "local":
                if was_local:
                    return "이미 로컬 엔진으로만 읽고 있습니다."
                self.local = True
                _choose("local")
                self.plan = self._client = None
                self._stop_running()
                self.switches.append({"from": old or "api", "to": "local", "reason": "사용자가 넘김", "by": "user"})
                message = f"{before} 사용을 멈추고 남은 쪽은 로컬 엔진의 글로 만듭니다. 다시 AI를 고르면 그 뒤의 쪽부터 AI가 읽습니다."
                self.log("  [읽는 계정 바꾸기] " + message)
            elif target == "api" and (old is not None or was_local) and not self._api_left() and self._api_offered():
                self.api = self.spare                      # the person's own choice, though automatic use is off
        if target == "local":
            _notify(self)
            return message
        with self._lock:
            if subscription_only:
                if target == old and target is not None:
                    return f"이미 {NAMES[old]} 구독에 연결되어 있습니다."
                if target not in PLANS or not status(target, refresh=True)["usable"]:
                    return "선택한 구독에 연결할 수 없어 현재 연결을 유지합니다. 로그인 상태를 확인하세요."
                if self.should_stop() or (_active is not self and self not in _team):
                    return "작업이 중지되어 구독을 전환하지 않았습니다."
            if old is not None:
                mark_exhausted(old, LEFT)
            note = ""
            going = None
            if subscription_only:
                release(target)
                going = target
            elif target in PLANS and target != old:
                state = status(target, refresh=True)
                if state["usable"]:
                    release(target)                        # going by hand: try it again even if it failed earlier
                    going = target
                else:
                    note = f"{NAMES[target]} 구독은 쓸 수 없어({state.get('reason') or '로그인 필요'}) 순서대로 고릅니다. "
            elif target == "api" and (old is not None or was_local):
                if self._api_left():
                    going = "api"
                else:
                    note = "API 키가 없거나 이번 실행 호출 상한에 닿아 순서대로 고릅니다. "
            if going is None:
                going = pick(self.requested)[0] or ("api" if (old is not None or was_local) and self._api_left() else None)
            if going is None and old is None:
                return note + "넘길 구독 계정이 없습니다. 지금 연결을 그대로 씁니다."
            if going is None and old is not None:
                release(old)                                # nothing to go to: keep the plan in use
                return note + f"넘길 구독 계정도 API 키도 없어 {NAMES[old]} 구독을 그대로 씁니다."
            self.plan = None if going == "api" else going
            self.local = False
            _choose(going)
            self._stay = True                               # the person's choice: no coming back on its own
            self._client = None
            self._stop_running()
            self.switches.append({"from": old or ("local" if was_local else "api"), "to": going, "reason": "사용자가 넘김", "by": "user"})
            message = note + f"{NAMES[old] + ' 구독을' if old else '로컬 엔진만 쓰기를' if was_local else 'API 키를'} 멈추고 {self.describe()}에 연결합니다."
            self.log("  [읽는 계정 바꾸기] " + message)
        _notify(self)
        return message

    def _run(self, args, *, input=None, timeout=None, capture_output=True, **kwargs):
        """Run the CLI until it replies, is switched, or the OCR run is stopped."""
        from .comparison_ai import _cancel
        _cancel(self.should_stop)
        popen = dict(kwargs)
        if input is not None and popen.get('stdin') is not None:
            raise ValueError('stdin and input arguments may not both be used.')
        if popen.get('stdin') is None:
            popen['stdin'] = subprocess.PIPE if input is not None else subprocess.DEVNULL
        if sys.platform != "win32":
            popen["start_new_session"] = True              # its own process group: killpg stops the CLI's children too
        proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen)
        with self._lock:
            self._procs.add(proc)
        done = threading.Event()
        cancelled = threading.Event()

        def cancel_on_stop():
            while not done.wait(0.1):
                # A CLI may be over while something it started still holds its output open: that is
                # waited for below, so [중지] must end it as well.
                if self.should_stop() and (proc.poll() is None or not done.wait(1)):
                    cancelled.set()
                    _kill_tree(proc)
                    return

        watcher = threading.Thread(target=cancel_on_stop, name="subscription-stop", daemon=True)
        watcher.start()
        if input is not None:
            # Written by a thread of its own: communicate() is called again and again below, and on POSIX it
            # sends no more of an input it could not finish the first time.
            pipe, proc.stdin = proc.stdin, None

            def send():
                try:
                    with pipe:
                        pipe.write(input)
                except (OSError, ValueError):
                    pass                                   # it ended without reading everything: its reply tells why

            threading.Thread(target=send, name="subscription-input", daemon=True).start()
        deadline = None if timeout is None else time.monotonic() + timeout
        try:
            while True:
                left = 1.0 if deadline is None else min(1.0, deadline - time.monotonic())
                try:
                    out, err = proc.communicate(timeout=max(left, 0.01))
                    break
                except subprocess.TimeoutExpired:
                    pass                                   # nothing read so far is lost; it goes on where it was
                if cancelled.is_set() or (deadline is not None and time.monotonic() >= deadline):
                    done.set()
                    _kill_tree(proc)
                    try:
                        out, err = proc.communicate(timeout=5)
                    except subprocess.TimeoutExpired:
                        out = err = None                   # a process that outlived the CLI keeps the pipe: not waited for
                    _cancel(self.should_stop)
                    raise subprocess.TimeoutExpired(args, timeout, out, err)
        finally:
            done.set()
            watcher.join()
            with self._lock:
                self._procs.discard(proc)
        _cancel(cancelled.is_set)
        return subprocess.CompletedProcess(args, proc.returncode, out, err)

    def _stop_running(self):
        for proc in list(self._procs):
            _kill_tree(proc)


def _kill_tree(proc):
    """Stop a CLI and what it started (npm's codex.cmd / gemini.cmd run node, which runs the program)."""
    if proc.poll() is not None and sys.platform == "win32":
        return
    try:
        if sys.platform == "win32":
            from .runtime import system_program
            subprocess.run([system_program("taskkill.exe"), "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=15, check=False,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    if proc.poll() is None:
        try:
            proc.kill()
        except OSError:
            pass


# ---- the run's connections, for the window ----
_active: Session | None = None
_team: list = []          # the other plans' sessions of a split run
ON_CHANGE = None          # the GUI sets a callable(state dict or None) while a run is going


_chosen = None                           # by the person during this run: a plan, "api" or "local"; its later rounds keep it


def _choose(value) -> None:
    global _chosen
    _chosen = value


def chosen(*value):
    """What the person chose with [바꾸기] in this run, or None; chosen(None) forgets it."""
    if value:
        _choose(value[0])
    return _chosen


def activate(session: Session, team=()) -> None:
    global _active, _team
    _active, _team = session, [member for member in team if member is not session]
    _notify(session)


def deactivate() -> None:
    global _active, _team
    _active, _team = None, []
    if ON_CHANGE is not None:
        ON_CHANGE(None)


def active() -> Session | None:
    return _active


def state() -> dict | None:
    """The run's connections for the window: the first session's state, with every session's
    connection in the label and the plans that are resting."""
    session = _active
    if session is None:
        return None
    data = session.state()
    labels = []
    for member in [session, *_team]:
        if member.available and member.short() not in labels:
            labels.append(member.short())
    if labels:
        data["label"] = " · ".join(labels)
    data["resting"] = resting()
    return data


def switch(target=None, *, after_pending=False, subscription_only=False) -> str:
    """[읽는 계정 바꾸기]: switch the running connection (see Session.switch); the other sessions
    of a split run that are on the same plan leave it too."""
    session = _active
    if session is None:
        return "지금 구독 계정으로 연결된 실행이 없습니다."
    old, was_local = session.plan, session.local
    team = [member for member in _team if member is not session and (
        target == "local" or was_local and member.local or old is not None and member.plan == old)]
    with ExitStack() as stack:
        if after_pending:
            for member in [session, *team]:
                stack.enter_context(member.pause_requests())
            for member in [session, *team]:
                member.wait_for_requests()
        if _active is not session or session.should_stop():
            return "작업이 끝나거나 중지되어 구독을 전환하지 않았습니다."
        message = session.switch(target, subscription_only=subscription_only)
        if old is not None and session.plan != old or session.local != was_local:
            for member in team:
                if member.local != session.local or member.plan == old:
                    member.switch(target, subscription_only=subscription_only)
    return message


def _notify(session) -> None:
    if ON_CHANGE is not None and (session is _active or session in _team):
        ON_CHANGE(state())


def probe(plan: str, client_factory=None, *, gemini_model=None) -> dict:
    """[연결 시험]: one small real request (a blank picture, a one-field answer) through the plan's own
    program, as a run sends it. Counts a little against the plan. {"ok", "seconds", "model", "error"}."""
    import base64
    from .claude_subscription import SubscriptionError
    picture = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAGUlEQVR4nGP8//8/AymAiSTVoxpGNQwpDQBVbQMdPVIhQwAAAABJRU5ErkJggg==")
    schema = {"type": "object", "additionalProperties": False, "required": ["ok"], "properties": {"ok": {"type": "boolean"}}}
    started = time.perf_counter()
    try:
        client = (client_factory or (lambda name: module(name).SubscriptionClient()))(plan)
        text, complete, finish, _tokens, actual = client.request(
            model_name=(gemini_model if plan == "gemini" and gemini_model else model(plan)), system="This is a connection test. Answer with the requested JSON only.",
            prompt='Connection test. Answer exactly {"ok": true}.', images=[picture], schema=schema)
    except (SubscriptionError, TimeoutError, OSError) as exc:
        return {"ok": False, "seconds": time.perf_counter() - started, "model": "", "error": str(exc)}
    return {"ok": bool(complete), "seconds": time.perf_counter() - started, "model": actual,
            "error": "" if complete else f"답이 JSON이 아닙니다({finish}): {text[:120]}"}
