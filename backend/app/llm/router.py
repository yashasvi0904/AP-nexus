"""Provider routing: pacing, rate-limit cooldowns, fallback chain and caching.

    Groq (primary model) → Groq (secondary model, separate rate bucket) → Gemini → caller's offline path

* Pacing: Groq reports remaining tokens for the current minute on every response. Before a call we
  estimate its size; if it doesn't fit we wait for the reset (up to `llm_max_wait_s`) or move on.
* Cooldown: a 429 parks that provider until its retry-after; timeouts/5xx park it briefly.
* Cache: identical (task, prompt version, input) → stored answer; rehearsing a demo costs 0 tokens.
* Every call — including skips and failures — is returned as an attempt log for the live view.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from app.core.config import Settings
from app.llm.providers import GeminiProvider, GroqProvider, InvalidOutput, LlmError, ProviderUnavailable, RateLimited

log = logging.getLogger("apnexus.llm")


class Provider(Protocol):
    kind: str
    model: str

    def complete_json(self, system: str, user: str, schema: dict, *, max_output_tokens: int = ...) -> Any: ...


@dataclass
class SlotState:
    remaining_tokens: int | None = None
    reset_at: float = 0.0
    cooldown_until: float = 0.0
    calls: int = 0
    failures: int = 0
    tokens_today: int = 0
    day: str = field(default_factory=lambda: date.today().isoformat())
    last_error: str | None = None


@dataclass
class Slot:
    provider: Provider
    state: SlotState = field(default_factory=SlotState)
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def label(self) -> str:
        return f"{self.provider.kind}/{self.provider.model}"


@dataclass
class LlmResult:
    data: dict[str, Any]
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    cached: bool
    attempts: list[dict[str, Any]]


class AllProvidersFailed(LlmError):
    def __init__(self, attempts: list[dict[str, Any]]):
        super().__init__("; ".join(f"{a['provider']}: {a['outcome']}" for a in attempts) or "no LLM provider configured")
        self.attempts = attempts


def estimate_tokens(*texts: str, output: int = 2000) -> int:
    """Conservative: measured ~4,200 tokens per invoice on gpt-oss-120b (≈2,600 prompt + ≈1,600 output incl. reasoning)."""
    return int(sum(len(t) for t in texts) / 3.0) + output


class LlmRouter:
    def __init__(self, slots: list[Slot], cache_dir: Path | None = None, max_wait_s: float = 12.0):
        self.slots = slots
        self.cache_dir = cache_dir
        self.max_wait_s = max_wait_s
        if cache_dir:
            cache_dir.mkdir(parents=True, exist_ok=True)

    @property
    def enabled(self) -> bool:
        return bool(self.slots)

    # ---- cache ------------------------------------------------------------------------------
    def _cache_path(self, key: str) -> Path | None:
        return self.cache_dir / f"{key}.json" if self.cache_dir else None

    @staticmethod
    def cache_key(task: str, version: str, system: str, user: str) -> str:
        return hashlib.sha256(f"{task}|{version}|{system}|{user}".encode()).hexdigest()

    # ---- main entry -------------------------------------------------------------------------
    def complete_json(self, *, task: str, version: str, system: str, user: str, schema: dict,
                      validate=None, max_output_tokens: int = 3000) -> LlmResult:
        key = self.cache_key(task, version, system, user)
        path = self._cache_path(key)
        if path and path.exists():
            cached = json.loads(path.read_text(encoding="utf-8"))
            return LlmResult(data=cached["data"], provider=cached["provider"], model=cached["model"], tokens_in=0,
                             tokens_out=0, latency_ms=0, cached=True,
                             attempts=[{"provider": f"{cached['provider']}/{cached['model']}", "outcome": "cache hit", "ms": 0}])

        attempts: list[dict[str, Any]] = []
        needed = estimate_tokens(system, user)
        for slot in self.slots:
            st = slot.state
            now = time.monotonic()
            if st.cooldown_until > now:
                attempts.append({"provider": slot.label, "outcome": f"skipped: cooling down {st.cooldown_until - now:.0f}s after {st.last_error}"})
                continue
            if st.remaining_tokens is not None and st.remaining_tokens < needed and st.reset_at > now:
                wait = st.reset_at - now
                if wait > self.max_wait_s:
                    attempts.append({"provider": slot.label, "outcome": f"skipped: per-minute token budget exhausted (resets in {wait:.0f}s)"})
                    continue
                attempts.append({"provider": slot.label, "outcome": f"paced: waited {wait:.1f}s for token budget reset"})
                time.sleep(wait)
            with slot.lock:
                t0 = time.perf_counter()
                try:
                    resp = slot.provider.complete_json(system, user, schema, max_output_tokens=max_output_tokens)
                    data = resp.data
                    if validate is not None:
                        validate(data)
                except RateLimited as exc:
                    self._fail(slot, "rate limited (429)", cooldown=exc.retry_after or 30)
                    attempts.append({"provider": slot.label, "outcome": "rate limited (429) → next provider", "ms": _ms(t0)})
                    continue
                except ProviderUnavailable as exc:
                    self._fail(slot, "unavailable", cooldown=20)
                    attempts.append({"provider": slot.label, "outcome": f"unavailable ({str(exc)[:80]}) → next provider", "ms": _ms(t0)})
                    continue
                except (InvalidOutput, ValueError) as exc:
                    self._fail(slot, "invalid output", cooldown=0)
                    attempts.append({"provider": slot.label, "outcome": f"invalid output ({str(exc)[:80]}) → next provider", "ms": _ms(t0)})
                    continue
                self._ok(slot, resp)
            attempts.append({"provider": slot.label, "outcome": "ok", "ms": resp.latency_ms,
                             "tokens": resp.tokens_in + resp.tokens_out})
            if path:
                path.write_text(json.dumps({"provider": slot.provider.kind, "model": slot.provider.model, "data": data}), encoding="utf-8")
            return LlmResult(data=data, provider=slot.provider.kind, model=slot.provider.model, tokens_in=resp.tokens_in,
                             tokens_out=resp.tokens_out, latency_ms=resp.latency_ms, cached=False, attempts=attempts)
        raise AllProvidersFailed(attempts)

    def _ok(self, slot: Slot, resp) -> None:
        st = slot.state
        st.calls += 1
        today = date.today().isoformat()
        if st.day != today:
            st.day, st.tokens_today = today, 0
        st.tokens_today += resp.tokens_in + resp.tokens_out
        st.last_error = None
        if resp.remaining_tokens is not None:
            st.remaining_tokens = resp.remaining_tokens
            st.reset_at = time.monotonic() + (resp.reset_tokens_s or 60)

    def _fail(self, slot: Slot, why: str, cooldown: float) -> None:
        st = slot.state
        st.failures += 1
        st.last_error = why
        if cooldown:
            st.cooldown_until = time.monotonic() + cooldown
        log.warning("LLM provider %s failed: %s", slot.label, why)

    def status(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        return [{"provider": s.label, "calls": s.state.calls, "failures": s.state.failures,
                 "tokens_today": s.state.tokens_today, "remaining_tokens_this_minute": s.state.remaining_tokens,
                 "cooling_down_s": max(0, round(s.state.cooldown_until - now)), "last_error": s.state.last_error}
                for s in self.slots]


def _ms(t0: float) -> int:
    return int((time.perf_counter() - t0) * 1000)


_router: LlmRouter | None = None
_router_lock = threading.Lock()


def build_router(settings: Settings) -> LlmRouter:
    order = [settings.llm_provider] + [p.strip() for p in settings.llm_fallbacks.split(",") if p.strip()]
    slots: list[Slot] = []
    seen: set[str] = set()
    for kind in order:
        if kind in seen or kind == "offline":
            continue
        seen.add(kind)
        try:
            if kind == "groq" and settings.groq_api_key and settings.groq_model:
                slots.append(Slot(GroqProvider(settings.groq_api_key, settings.groq_model, settings.llm_timeout_s)))
                if settings.groq_secondary_model and settings.groq_secondary_model != settings.groq_model:
                    slots.append(Slot(GroqProvider(settings.groq_api_key, settings.groq_secondary_model, settings.llm_timeout_s)))
            elif kind == "gemini" and settings.gemini_api_key:
                slots.append(Slot(GeminiProvider(settings.gemini_api_key, settings.gemini_model, settings.llm_timeout_s)))
        except Exception:  # missing SDK etc. — never block the pipeline
            log.exception("Could not initialise LLM provider %s", kind)
    cache = settings.storage_dir / "llm_cache" if settings.llm_cache_enabled else None
    return LlmRouter(slots, cache_dir=cache, max_wait_s=settings.llm_max_wait_s)


def get_router(settings: Settings) -> LlmRouter:
    global _router
    with _router_lock:
        if _router is None:
            _router = build_router(settings)
        return _router


def reset_router() -> None:
    global _router
    with _router_lock:
        _router = None
