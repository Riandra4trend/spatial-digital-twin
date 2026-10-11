"""Thin Gemini wrapper (google-genai) with the PRD's privacy rules built in.

* Gemini never computes sizes or runs simulations: it only maps language to editor functions, proposes walls
  from a floor-plan image, writes summaries from metrics JSON and suggests labels for masked crops.
* Free-tier content may be used to improve Google's products, so imagery is only sent after people are masked
  and faces blurred, and spaces flagged as private homes never use Gemini on the free tier.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from functools import lru_cache
from typing import Any

from ..config import get_settings

log = logging.getLogger("sdt.gemini")


class GeminiUnavailable(RuntimeError):
    """Gemini is not configured, blocked by policy, or failed; callers fall back to deterministic logic."""


class _Throttle:
    """Keeps us under the free-tier per-project rate limits (requests per minute)."""

    def __init__(self, rpm: int) -> None:
        self.rpm, self.lock, self.calls = rpm, threading.Lock(), []

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            self.calls = [t for t in self.calls if now - t < 60]
            if len(self.calls) >= self.rpm:
                sleep = 60 - (now - self.calls[0]) + 0.05
                if sleep > 20:
                    raise GeminiUnavailable("Gemini rate limit reached; try again in a minute")
                time.sleep(max(sleep, 0))
            self.calls.append(time.monotonic())


_throttle = _Throttle(rpm=10)


def gemini_status() -> dict[str, Any]:
    s = get_settings()
    try:
        import google.genai  # noqa: F401

        sdk = True
    except ImportError:
        sdk = False
    return {
        "configured": bool(s.gemini_api_key) and sdk,
        "sdk_installed": sdk,
        "tier": s.gemini_tier,
        "models": {"editing": s.gemini_model_flash, "floorplan": s.gemini_model_flash,
                   "summaries": s.gemini_model_lite, "labels": s.gemini_model_lite},
        "policy": [
            "Gemini never computes sizes or simulation numbers.",
            "Imagery is sent only after people are masked and faces blurred.",
            "Private-home spaces never use Gemini on the free tier.",
        ],
    }


@lru_cache
def _client():
    s = get_settings()
    if not s.gemini_api_key:
        raise GeminiUnavailable("SDT_GEMINI_API_KEY is not set")
    try:
        from google import genai
        from google.genai import types
    except ImportError as e:  # pragma: no cover
        raise GeminiUnavailable("google-genai is not installed") from e
    return genai.Client(api_key=s.gemini_api_key,
                        http_options=types.HttpOptions(timeout=int(s.gemini_timeout_s * 1000)))


def check_policy(*, private_home: bool, imagery: bool = False, people_masked: bool = True) -> None:
    s = get_settings()
    if private_home and s.gemini_tier == "free":
        raise GeminiUnavailable("private-home spaces stay off the Gemini free tier")
    if imagery and not people_masked:
        raise GeminiUnavailable("frames must have people masked and faces blurred before they are sent")


def _call(model: str, contents: Any, config_kwargs: dict[str, Any]):
    from google.genai import types

    _throttle.wait()
    try:
        return _client().models.generate_content(model=model, contents=contents,
                                                 config=types.GenerateContentConfig(**config_kwargs))
    except GeminiUnavailable:
        raise
    except Exception as e:  # network errors, quota, safety blocks…
        log.warning("Gemini call failed: %s", e)
        raise GeminiUnavailable(f"Gemini request failed: {type(e).__name__}") from e


def generate_json(model: str, prompt: str | list[Any], schema: dict[str, Any], *, system: str | None = None,
                  temperature: float = 0.1) -> Any:
    resp = _call(model, prompt, {"system_instruction": system, "temperature": temperature,
                                 "response_mime_type": "application/json", "response_json_schema": schema})
    text = (resp.text or "").strip()
    try:
        return json.loads(text)
    except ValueError as e:
        raise GeminiUnavailable("Gemini returned invalid JSON") from e


def generate_text(model: str, prompt: str, *, system: str | None = None, temperature: float = 0.3) -> str:
    resp = _call(model, prompt, {"system_instruction": system, "temperature": temperature})
    text = (resp.text or "").strip()
    if not text:
        raise GeminiUnavailable("Gemini returned an empty answer")
    return text


def function_calls(model: str, prompt: str, functions: list[dict[str, Any]], *, system: str | None = None) -> tuple[
        list[tuple[str, dict[str, Any]]], str]:
    """Ask Gemini to choose editor functions. Returns ([(name, args)], free text)."""
    from google.genai import types

    decls = [types.FunctionDeclaration(name=f["name"], description=f["description"],
                                       parameters_json_schema=f["parameters"]) for f in functions]
    resp = _call(model, prompt, {
        "system_instruction": system, "temperature": 0.0, "tools": [types.Tool(function_declarations=decls)],
        "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
        "tool_config": types.ToolConfig(function_calling_config=types.FunctionCallingConfig(mode="ANY")),
    })
    calls = [(fc.name, dict(fc.args or {})) for fc in (resp.function_calls or [])]
    text = ""
    try:
        text = resp.text or ""
    except Exception:  # text accessor raises when only function calls are present in some SDK versions
        text = ""
    return calls, text


def image_part(data: bytes, mime: str = "image/png"):
    from google.genai import types

    return types.Part.from_bytes(data=data, mime_type=mime)
