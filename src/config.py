from __future__ import annotations

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

SUPPORTED_PROVIDERS = ("gemini", "groq", "openai")


class ConfigError(RuntimeError):
    """Raised when the environment is missing or contains invalid settings."""


@dataclass(frozen=True)
class Settings:
    llm_provider: str
    gemini_api_key: str | None
    gemini_model: str
    groq_api_key: str | None
    groq_model: str
    openai_api_key: str | None
    openai_model: str
    postgres_host: str
    postgres_port: int
    postgres_db: str
    postgres_user: str
    postgres_password: str
    statement_timeout_ms: int

    def active_api_key(self) -> str:
        """Return the API key for the selected provider or fail loudly."""
        key = {
            "gemini": self.gemini_api_key,
            "groq": self.groq_api_key,
            "openai": self.openai_api_key,
        }[self.llm_provider]
        if not key:
            raise ConfigError(
                f"LLM_PROVIDER={self.llm_provider} but no API key is set. "
                f"Add {self.llm_provider.upper()}_API_KEY to your .env file."
            )
        return key


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    if value is None:
        return None
    value = value.strip()
    return value or default


def load_settings() -> Settings:
    provider = (_env("LLM_PROVIDER", "gemini") or "gemini").lower()
    if provider not in SUPPORTED_PROVIDERS:
        raise ConfigError(
            f"Unsupported LLM_PROVIDER '{provider}'. Choose one of: {', '.join(SUPPORTED_PROVIDERS)}."
        )

    return Settings(
        llm_provider=provider,
        gemini_api_key=_env("GEMINI_API_KEY"),
        gemini_model=_env(
            "GEMINI_MODEL", "gemini-2.5-flash") or "gemini-2.5-flash",
        groq_api_key=_env("GROQ_API_KEY"),
        groq_model=_env(
            "GROQ_MODEL", "llama-3.3-70b-versatile") or "llama-3.3-70b-versatile",
        openai_api_key=_env("OPENAI_API_KEY"),
        openai_model=_env("OPENAI_MODEL", "gpt-4o-mini") or "gpt-4o-mini",
        postgres_host=_env("POSTGRES_HOST", "localhost") or "localhost",
        postgres_port=int(_env("POSTGRES_PORT", "5432") or "5432"),
        postgres_db=_env("POSTGRES_DB", "shop") or "shop",
        postgres_user=_env("POSTGRES_USER", "postgres") or "postgres",
        postgres_password=_env("POSTGRES_PASSWORD", "postgres") or "postgres",
        statement_timeout_ms=int(
            _env("STATEMENT_TIMEOUT_MS", "5000") or "5000"),
    )
