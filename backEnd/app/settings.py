"""App settings, read from environment variables or a .env file."""
from __future__ import annotations

import secrets
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Signs the session cookie. A random value is generated when unset, which is
    # fine for the prototype: sessions live in memory and end on restart anyway.
    secret_key: str = secrets.token_urlsafe(32)
    # Fernet key used to encrypt API keys held in session memory.
    # Generated per process when unset.
    encryption_key: str = ""

    session_idle_minutes: int = 30
    session_max_hours: int = 8
    max_upload_mb: int = 20
    max_documents_per_session: int = 3
    max_messages_per_document: int = 200
    report_ttl_minutes: int = 10

    # Set to true when the frontend is served over HTTPS.
    cookie_secure: bool = False
    # Optional company key used when the user has not entered their own.
    company_openai_key: str = ""
    company_anthropic_key: str = ""
    company_gemini_key: str = ""
    company_groq_key: str = ""
    ollama_base_url: str = "http://localhost:11434"

    cors_origins: str = "http://localhost:5173"

    # Folder with the built frontend (index.html + assets). When set, the backend
    # serves the app itself, so frontend and API share one origin (single-service hosting).
    static_dir: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
