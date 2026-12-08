"""
Provider-agnostic structured-output LLM client.

Gemini, Groq, and OpenAI each expose different schema features on their free tiers,
so every provider uses JSON mode. The JSON Schema is injected into the system prompt,
and every reply is validated by Pydantic. On a validation failure, the client retries
once and shows the model its own error. Transient server errors (503, 429, and similar)
are retried with exponential backoff.
"""
from __future__ import annotations

import json
import re
import time
from abc import ABC, abstractmethod
from typing import TypeVar

from openai import OpenAI
from groq import Groq
from google import genai
from google.genai import types
from pydantic import BaseModel, ValidationError

from .config import ConfigError, Settings, load_settings

T = TypeVar("T", bound=BaseModel)

JSON_RULES = (
    "Respond with a single JSON object only. No prose, no markdown fences, no comments. "
    "The object must conform exactly to the JSON Schema below."
)

TRANSIENT_CODES = {429, 500, 502, 503, 504}
MAX_TRANSIENT_RETRIES = 4


class LLMError(RuntimeError):
    """Raised when a provider call fails or the output never validates."""


def _is_transient(exc: Exception) -> bool:
    """True for errors that are likely temporary: overload, rate limit, server error."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int) and code in TRANSIENT_CODES:
        return True
    text = str(exc).upper()
    return any(token in text for token in ("UNAVAILABLE", "RESOURCE_EXHAUSTED", "TIMEOUT"))


class StructuredLLM(ABC):
    provider_name: str = "base"

    def __init__(self, model: str, temperature: float = 0.0, max_retries: int = 1):
        self.model = model
        self.temperature = temperature
        self.max_retries = max_retries

    @abstractmethod
    def _chat_json(self, system: str, user: str) -> str:
        """Send one request in JSON mode and return the raw text reply."""

    def _call_with_backoff(self, system: str, user: str) -> str:
        """Call the provider, retrying transient errors with exponential backoff."""
        for attempt in range(MAX_TRANSIENT_RETRIES + 1):
            try:
                return self._chat_json(system, user)
            except Exception as exc:
                if not _is_transient(exc) or attempt == MAX_TRANSIENT_RETRIES:
                    raise
                time.sleep(min(2 ** attempt * 2, 30))  # 2, 4, 8, 16 seconds
        raise AssertionError("unreachable")

    def generate(self, system: str, user: str, schema: type[T]) -> T:
        schema_json = json.dumps(schema.model_json_schema(), indent=2)
        full_system = f"{system}\n\n{JSON_RULES}\n\nJSON Schema:\n{schema_json}"

        prompt = user
        last_error: ValidationError | None = None

        for _ in range(self.max_retries + 1):
            try:
                raw = self._call_with_backoff(full_system, prompt)
            except Exception as exc:
                raise LLMError(
                    f"{self.provider_name} request failed: {exc}") from exc

            try:
                return schema.model_validate_json(_strip_fences(raw))
            except ValidationError as exc:
                last_error = exc
                prompt = (
                    f"{user}\n\n"
                    f"Your previous reply failed validation:\n{exc}\n"
                    "Return a corrected JSON object only."
                )

        raise LLMError(
            f"{self.provider_name} returned output that failed validation after "
            f"{self.max_retries + 1} attempt(s): {last_error}"
        )


class GeminiClient(StructuredLLM):
    provider_name = "gemini"

    def __init__(self, api_key: str, model: str, **kwargs):
        super().__init__(model, **kwargs)
        self._client = genai.Client(api_key=api_key)

    def _chat_json(self, system: str, user: str) -> str:
        response = self._client.models.generate_content(
            model=self.model,
            contents=user,
            config=types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                temperature=self.temperature,
            ),
        )
        return response.text or ""


class _OpenAICompatibleClient(StructuredLLM):
    """Shared logic for providers with an OpenAI-style chat completions API."""

    def __init__(self, client, model: str, **kwargs):
        super().__init__(model, **kwargs)
        self._client = client

    def _chat_json(self, system: str, user: str) -> str:
        response = self._client.chat.completions.create(
            model=self.model,
            temperature=self.temperature,
            response_format={"type": "json_object"},
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        )
        return response.choices[0].message.content or ""


class GroqClient(_OpenAICompatibleClient):
    provider_name = "groq"

    def __init__(self, api_key: str, model: str, **kwargs):
        super().__init__(Groq(api_key=api_key), model, **kwargs)


class OpenAIClient(_OpenAICompatibleClient):
    provider_name = "openai"

    def __init__(self, api_key: str, model: str, **kwargs):
        super().__init__(OpenAI(api_key=api_key), model, **kwargs)


def _strip_fences(text: str) -> str:
    """Remove ```json fences if a model adds them despite instructions."""
    text = text.strip()
    match = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, flags=re.DOTALL)
    return match.group(1) if match else text


def create_llm(settings: Settings | None = None) -> StructuredLLM:
    """Factory that returns the client for LLM_PROVIDER in .env."""
    s = settings or load_settings()
    api_key = s.active_api_key()  # raises ConfigError if missing

    if s.llm_provider == "gemini":
        return GeminiClient(api_key=api_key, model=s.gemini_model)
    if s.llm_provider == "groq":
        return GroqClient(api_key=api_key, model=s.groq_model)
    if s.llm_provider == "openai":
        return OpenAIClient(api_key=api_key, model=s.openai_model)

    raise ConfigError(f"Unknown provider: {s.llm_provider}")


if __name__ == "__main__":
    # Smoke test: python -m src.llm
    from pydantic import Field

    class Ping(BaseModel):
        ok: bool
        provider_echo: str = Field(min_length=1)

    llm = create_llm()
    result = llm.generate(
        system="You are a health check. Set ok to true and provider_echo to the word 'pong'.",
        user="Ping.",
        schema=Ping,
    )
    print(f"[{llm.provider_name}:{llm.model}] {result.model_dump()}")
