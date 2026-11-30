"""LLM provider adapters. Each returns parsed JSON + token usage + rate-limit info, and maps
provider-specific errors onto three categories the router understands."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any


class LlmError(Exception):
    pass


class RateLimited(LlmError):
    def __init__(self, msg: str, retry_after: float | None = None):
        super().__init__(msg)
        self.retry_after = retry_after


class ProviderUnavailable(LlmError):
    """Timeouts, 5xx, overload, connection errors — try another provider."""


class InvalidOutput(LlmError):
    """The provider answered but not with valid JSON for our schema."""


@dataclass
class ProviderResponse:
    data: dict[str, Any]
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    remaining_tokens: int | None = None
    reset_tokens_s: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def parse_duration(value: str | None) -> float | None:
    """Groq reset headers look like '585ms', '7.66s', '1m26.4s', '2h3m'."""
    if not value:
        return None
    total, found = 0.0, False
    for num, unit in re.findall(r"([\d.]+)(ms|h|m|s)", value):
        found = True
        total += float(num) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600}[unit]
    if found:
        return total
    try:
        return float(value)
    except ValueError:
        return None


def _loads(text: str) -> dict[str, Any]:
    text = (text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(json)?|```$", "", text, flags=re.M).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise InvalidOutput(f"Response is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise InvalidOutput("Response JSON is not an object")
    return data


class GroqProvider:
    """Groq via its OpenAI-compatible endpoint, with strict JSON-schema output."""

    kind = "groq"

    def __init__(self, api_key: str, model: str, timeout_s: int):
        from openai import OpenAI

        self.model = model
        self._client = OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1", timeout=timeout_s, max_retries=0)

    def complete_json(self, system: str, user: str, schema: dict, *, max_output_tokens: int = 3000) -> ProviderResponse:
        import openai

        t0 = time.perf_counter()
        kwargs: dict[str, Any] = dict(
            model=self.model, temperature=0, max_completion_tokens=max_output_tokens,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
            response_format={"type": "json_schema", "json_schema": {"name": "extraction", "schema": schema, "strict": True}},
        )
        if "gpt-oss" in self.model:
            kwargs["reasoning_effort"] = "low"  # fewer hidden reasoning tokens → faster, cheaper on the TPM budget
        try:
            raw = self._client.chat.completions.with_raw_response.create(**kwargs)
        except openai.RateLimitError as exc:
            retry = parse_duration(exc.response.headers.get("retry-after")) if exc.response is not None else None
            raise RateLimited(str(exc)[:300], retry) from exc
        except (openai.APITimeoutError, openai.APIConnectionError, openai.InternalServerError) as exc:
            raise ProviderUnavailable(str(exc)[:300]) from exc
        except openai.BadRequestError as exc:  # e.g. output failed schema validation server-side
            raise InvalidOutput(str(exc)[:300]) from exc
        except openai.APIStatusError as exc:
            raise ProviderUnavailable(f"HTTP {exc.status_code}: {str(exc)[:250]}") from exc
        completion = raw.parse()
        headers = raw.headers
        data = _loads(completion.choices[0].message.content or "")
        usage = completion.usage
        remaining = headers.get("x-ratelimit-remaining-tokens")
        return ProviderResponse(
            data=data, tokens_in=getattr(usage, "prompt_tokens", 0) or 0, tokens_out=getattr(usage, "completion_tokens", 0) or 0,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            remaining_tokens=int(remaining) if remaining and remaining.isdigit() else None,
            reset_tokens_s=parse_duration(headers.get("x-ratelimit-reset-tokens")),
        )


class GeminiProvider:
    kind = "gemini"

    def __init__(self, api_key: str, model: str, timeout_s: int):
        from google import genai
        from google.genai import types

        self.model = model
        self._types = types
        self._client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=timeout_s * 1000))

    def complete_json(self, system: str, user: str, schema: dict, *, max_output_tokens: int = 3000,
                      image: bytes | None = None, image_mime: str = "image/png") -> ProviderResponse:
        from google.genai import errors

        t = self._types
        contents: list[Any] = [user]
        if image is not None:
            contents.insert(0, t.Part.from_bytes(data=image, mime_type=image_mime))
        cfg = t.GenerateContentConfig(system_instruction=system, temperature=0, max_output_tokens=max_output_tokens,
                                      response_mime_type="application/json", response_json_schema=schema)
        t0 = time.perf_counter()
        try:
            resp = self._client.models.generate_content(model=self.model, contents=contents, config=cfg)
        except errors.ClientError as exc:
            if getattr(exc, "code", None) == 429:
                raise RateLimited(str(exc)[:300]) from exc
            raise InvalidOutput(str(exc)[:300]) from exc
        except errors.ServerError as exc:
            raise ProviderUnavailable(str(exc)[:300]) from exc
        except Exception as exc:  # timeouts / transport errors surface as various httpx exceptions
            raise ProviderUnavailable(f"{type(exc).__name__}: {str(exc)[:250]}") from exc
        data = _loads(resp.text or "")
        um = getattr(resp, "usage_metadata", None)
        return ProviderResponse(data=data, tokens_in=getattr(um, "prompt_token_count", 0) or 0,
                                tokens_out=getattr(um, "candidates_token_count", 0) or 0,
                                latency_ms=int((time.perf_counter() - t0) * 1000))
