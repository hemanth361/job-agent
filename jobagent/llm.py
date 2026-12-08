"""LLM provider chain with failover.

Each provider is tried in order; one that is unconfigured (no key) is skipped, and one
that errors or refuses hands over to the next. When every provider fails, callers get
`None` and fall back to their deterministic path, so the pipeline never stops because
an API is down. Order comes from JOBAGENT_LLM_CHAIN (default "gemini,claude": the
cheap model drafts, Claude is the fallback).
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Protocol

import requests

log = logging.getLogger(__name__)


class Provider(Protocol):
    name: str

    def available(self) -> bool: ...
    def complete(self, system: str, prompt: str, max_tokens: int) -> str: ...


class ClaudeProvider:
    name = "claude"

    def __init__(self, model: str | None = None):
        self.model = model or os.getenv("JOBAGENT_CLAUDE_MODEL", "claude-opus-5-5")

    def available(self) -> bool:
        return bool(os.getenv("ANTHROPIC_API_KEY") or os.getenv("ANTHROPIC_AUTH_TOKEN"))

    def complete(self, system: str, prompt: str, max_tokens: int) -> str:
        import anthropic  # imported lazily so tests and Gemini-only runs don't need it

        client = anthropic.Anthropic()
        resp = client.beta.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": os.getenv("JOBAGENT_CLAUDE_EFFORT", "medium")},
            # Server-side refusal fallback: a policy decline is retried on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            raise RuntimeError("claude refused the request")
        return "".join(b.text for b in resp.content if b.type == "text")


class GeminiProvider:
    name = "gemini"
    URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"

    def __init__(self, model: str | None = None):
        self.model = model or os.getenv("JOBAGENT_GEMINI_MODEL", "gemini-2.5-flash")

    def available(self) -> bool:
        return bool(os.getenv("GEMINI_API_KEY"))

    def complete(self, system: str, prompt: str, max_tokens: int) -> str:
        r = requests.post(
            self.URL.format(model=self.model),
            headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]},
            json={
                "systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": max_tokens, "responseMimeType": "application/json"},
            },
            timeout=120,
        )
        r.raise_for_status()
        cands = r.json().get("candidates") or []
        if not cands:
            raise RuntimeError("gemini returned no candidates (blocked or empty)")
        return "".join(p.get("text", "") for p in cands[0].get("content", {}).get("parts", []))


PROVIDERS = {"claude": ClaudeProvider, "gemini": GeminiProvider}


@dataclass
class ChainResult:
    text: str
    provider: str


class LLMChain:
    def __init__(self, providers: list[Provider] | None = None):
        if providers is None:
            order = os.getenv("JOBAGENT_LLM_CHAIN", "gemini,claude")
            providers = [PROVIDERS[n.strip()]() for n in order.split(",") if n.strip() in PROVIDERS]
        self.providers = providers

    def complete(self, system: str, prompt: str, max_tokens: int = 8000) -> ChainResult | None:
        for p in self.providers:
            if not p.available():
                continue
            try:
                return ChainResult(p.complete(system, prompt, max_tokens), p.name)
            except Exception as exc:  # noqa: BLE001 - any provider failure means try the next one
                log.warning("LLM provider %s failed, trying next: %s", p.name, exc)
        return None
