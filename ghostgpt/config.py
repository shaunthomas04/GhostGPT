"""Application settings loaded from .env (or environment variables)."""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    bungie_api_key: str
    bungie_client_id: str
    bungie_client_secret: str
    openai_api_key: str
    bungie_redirect_uri: str = "https://localhost:7777/callback"
    llm_model: str = "gpt-4o"
    ghostgpt_home: Path = Path.home() / ".ghostgpt"


settings = Settings()  # type: ignore[call-arg]
