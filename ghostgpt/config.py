"""Application settings, loaded from .env (or environment variables).

Single source of configuration. Nothing else reads os.environ directly.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    # Bungie application credentials.
    bungie_api_key: str
    bungie_client_id: str
    bungie_client_secret: str
    bungie_redirect_uri: str = "https://localhost:7777/callback"

    # LLM.
    openai_api_key: str
    llm_model: str = "gpt-4o"

    # Where caches, tokens, and the audit log live.
    ghostgpt_home: Path = Path.home() / ".ghostgpt"

    # Bulk-transfer pacing — keeps us under Bungie's per-endpoint rate limits.
    transfer_delay_seconds: float = 1.0
    transfer_max_retries: int = 4


settings = Settings()  # type: ignore[call-arg]
