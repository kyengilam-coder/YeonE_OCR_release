"""The API keys of the providers behind the signed-in plans: Claude, then ChatGPT, then Gemini.

subscriptions.Session comes here when no plan is left. It costs money, so one budget of calls covers all keys; a key
that keeps failing is out for the run. When none is left the pages keep the reading of the local engines."""
from __future__ import annotations

import threading
import time

ORDER = ("anthropic", "openai", "gemini")
CALLS = 300                          # answers one run may buy
TOGETHER = 3                         # requests at a time: new keys have low rate limits
RETRY_WAIT = 15.0
MISSES = 3                           # failures in a row that take a provider out for the run
TIMEOUT = 180.0
MODEL_NAME = "api"                   # asked of no plan: a stored API answer is never taken for a plan's own


def _hopeless(exc) -> bool:
    """The key, the model or the balance is refused: the next request would be too."""
    from .reader_gemini import is_daily_quota
    code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    text = str(exc).lower()
    if code == 429:                      # Gemini speaks of "plan and billing details" at a limit per minute too
        return "insufficient_quota" in text or "credit balance" in text or is_daily_quota(text)
    return code in (401, 402, 403, 404) or any(word in text for word in (
        "insufficient_quota", "credit balance", "billing", "api key not valid", "invalid api key", "invalid_api_key"))


class NotWanted(Exception):
    """The connection moved elsewhere while the request waited its turn: nothing was sent."""


class ApiChain:
    """The request contract of comparison_ai.ApiTransport over several providers, in order."""

    subscription = False

    def __init__(self, keys, models=None, calls=CALLS, *, log=print, should_stop=lambda: False, factory=None, sleep=time.sleep):
        """``keys``: {provider: [key, ...]}."""
        from .providers import DEFAULT_MODELS
        self._links = []
        if factory is None:
            from .comparison_ai import ApiTransport
            factory = lambda provider, model, key, calls: ApiTransport(provider, model, key, calls, timeout_seconds=TIMEOUT)
        for provider in ORDER:
            for key in keys.get(provider) or ():
                model = (models or {}).get(provider) or DEFAULT_MODELS[provider]
                self._links.append({"provider": provider, "model": model, "misses": 0, "out": False, "client": factory(provider, model, key, calls)})
        self.calls, self.used = int(calls), 0
        self.log, self.should_stop, self._sleep = log, should_stop, sleep
        self._lock, self._gate = threading.Lock(), threading.Semaphore(TOGETHER)

    def _first(self):
        return next((link for link in self._links if not link["out"]), None)

    @property
    def left(self) -> int:
        return max(0, self.calls - self.used) if self._first() is not None else 0

    @property
    def provider(self):
        link = self._first()
        return link["provider"] if link else None

    @property
    def model(self):
        link = self._first()
        return link["model"] if link else ""

    @property
    def transport(self):
        return f"{self.provider or 'no'}-api-key"

    def names(self) -> str:
        from .providers import PROVIDER_LABELS
        return " → ".join(dict.fromkeys(PROVIDER_LABELS[link["provider"]] for link in self._links))

    def request(self, *, model_name, system, prompt, images, schema, wanted=lambda: True):
        from .claude_subscription import SubscriptionError
        from .comparison_ai import _cancel
        from .providers import PROVIDER_LABELS
        reason, unfinished = "쓸 수 있는 API 키가 없습니다", None
        with self._gate:
            for link in self._links:
                name = PROVIDER_LABELS[link["provider"]]
                for attempt in range(2):
                    _cancel(self.should_stop)
                    if not wanted():
                        raise NotWanted
                    with self._lock:
                        if link["out"]:
                            break
                        if self.used >= self.calls:
                            raise SubscriptionError(f"이번 실행의 API 호출 상한({self.calls}회)에 도달했습니다.")
                        self.used += 1
                    try:
                        answer = link["client"].request(model_name=link["model"], system=system, prompt=prompt, images=images, schema=schema)
                    except Exception as exc:
                        reason = f"{name}: {_short(exc)}"
                        if _hopeless(exc):
                            self._out(link, name, reason)
                            break
                        if attempt == 0:
                            self._wait(RETRY_WAIT)
                            continue
                        with self._lock:
                            link["misses"] += 1
                            missed = link["misses"] >= MISSES
                        if missed:
                            self._out(link, name, reason)
                        break
                    link["misses"] = 0
                    if answer[1]:
                        return answer
                    unfinished = answer                      # refused or cut short: the next provider may answer it
                    break
        if unfinished is not None:
            return unfinished
        error = SubscriptionError(f"API로도 읽지 못했습니다 — {reason}")
        error.kind = "temporary"
        raise error

    def _out(self, link, name, reason):
        with self._lock:
            if link["out"]:
                return
            link["out"] = True
            following = self._first()
        self.log(f"  {name} API를 이번 실행에서 더 쓰지 않습니다 — {reason} → "
                 + (f"{_label(following['provider'])} API로 넘어갑니다." if following else "쓸 수 있는 API가 없어 남은 쪽은 로컬 엔진으로 읽습니다."))

    def _wait(self, seconds):
        for _ in range(int(seconds * 2)):
            if self.should_stop():
                return
            self._sleep(0.5)


def _label(provider):
    from .providers import PROVIDER_LABELS
    return PROVIDER_LABELS[provider]


def _short(exc) -> str:
    import re
    return re.sub(r"(sk-|AIza)[A-Za-z0-9_*.-]+", "[키]", " ".join(str(exc).split()))[:160] or type(exc).__name__


def from_args(args, cli, *, by_hand=False):
    """The chain a run may use, or None: only when it was allowed and a key is there. ``by_hand``: the chain to offer
    in the window when automatic use is off; nothing is sent unless the person chooses it."""
    if not by_hand and not getattr(args, "local_ai_api_fallback", False):
        return None
    from .readers import environment_key, split_keys
    keys = {provider: split_keys(provider, environment_key(provider)) for provider in ORDER}
    if not any(keys.values()):
        return None
    held = getattr(args, "_api_held", None)      # one budget, and one list of refused keys, for every round of a run
    if held:
        return held[0]
    models = dict(part.split("=", 1) for part in getattr(args, "local_ai_api_model", None) or () if "=" in part)
    calls = getattr(args, "local_ai_api_calls", None) or CALLS
    if getattr(args, "max_calls", 0):
        calls = min(calls, args.max_calls)
    chain = ApiChain(keys, models, calls, log=cli.log, should_stop=cli.CANCEL.is_set)
    if held is not None:
        held.append(chain)
    return chain
