"""LLM routing: fallback, cooldown on 429, pacing, caching — with fake providers (no network)."""
from __future__ import annotations

import pytest

from app.llm.providers import InvalidOutput, ProviderResponse, ProviderUnavailable, RateLimited, parse_duration
from app.llm.router import AllProvidersFailed, LlmRouter, Slot


class Fake:
    def __init__(self, kind, model, behaviour):
        self.kind, self.model, self.behaviour, self.calls = kind, model, list(behaviour), 0

    def complete_json(self, system, user, schema, *, max_output_tokens=3000):
        self.calls += 1
        b = self.behaviour.pop(0) if self.behaviour else "ok"
        if b == "429":
            raise RateLimited("too many", retry_after=30)
        if b == "503":
            raise ProviderUnavailable("overloaded")
        if b == "bad":
            raise InvalidOutput("not json")
        return ProviderResponse(data={"answer": self.model}, tokens_in=100, tokens_out=50, latency_ms=5,
                                remaining_tokens=b if isinstance(b, int) else 7000, reset_tokens_s=40)


def _router(*fakes, cache=None):
    return LlmRouter([Slot(f) for f in fakes], cache_dir=cache, max_wait_s=1)


def _call(r, user="doc"):
    return r.complete_json(task="t", version="v1", system="s", user=user, schema={})


def test_rate_limit_falls_back_and_cools_down():
    a, b = Fake("groq", "big", ["429"]), Fake("gemini", "lite", [])
    r = _router(a, b)
    res = _call(r)
    assert res.provider == "gemini"
    assert [x["outcome"].split(" ")[0] for x in res.attempts] == ["rate", "ok"]
    res2 = _call(r, user="doc2")  # groq is cooling down → skipped without a call
    assert a.calls == 1 and res2.provider == "gemini"
    assert "cooling down" in res2.attempts[0]["outcome"]


def test_unavailable_and_invalid_output_move_to_next_provider():
    r = _router(Fake("groq", "a", ["503"]), Fake("groq", "b", ["bad"]), Fake("gemini", "c", []))
    res = _call(r)
    assert res.model == "c" and len(res.attempts) == 3


def test_validation_failure_counts_as_invalid_output():
    r = _router(Fake("groq", "a", []), Fake("gemini", "b", []))

    def validate(data):
        if data["answer"] == "a":
            raise ValueError("schema mismatch")

    res = r.complete_json(task="t", version="v", system="s", user="u", schema={}, validate=validate)
    assert res.model == "b"


def test_all_failed_raises_with_attempt_log():
    r = _router(Fake("groq", "a", ["429"]), Fake("gemini", "b", ["503"]))
    with pytest.raises(AllProvidersFailed) as exc:
        _call(r)
    assert len(exc.value.attempts) == 2


def test_exhausted_budget_is_skipped_when_reset_is_far():
    a, b = Fake("groq", "a", [10, "ok"]), Fake("gemini", "b", [])
    r = _router(a, b)
    _call(r, "first")                  # leaves only 10 tokens this minute (reset in 40s > max_wait 1s)
    res = _call(r, "second")
    assert res.provider == "gemini" and a.calls == 1
    assert "budget exhausted" in res.attempts[0]["outcome"]


def test_cache_hit_costs_no_tokens(tmp_path):
    a = Fake("groq", "a", [])
    r = _router(a, cache=tmp_path)
    first = _call(r)
    second = _call(r)
    assert a.calls == 1 and second.cached and second.tokens_in == 0 and second.data == first.data


def test_no_providers_means_disabled():
    r = _router()
    assert not r.enabled
    with pytest.raises(AllProvidersFailed):
        _call(r)


@pytest.mark.parametrize("raw,secs", [("585ms", 0.585), ("7.66s", 7.66), ("1m26.4s", 86.4), ("2", 2.0), (None, None)])
def test_parse_groq_durations(raw, secs):
    assert parse_duration(raw) == (pytest.approx(secs) if secs is not None else None)
