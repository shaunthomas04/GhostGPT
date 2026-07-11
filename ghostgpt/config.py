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

    # Where caches, tokens, and the audit log live. In the Docker image this is
    # set to /data and volume-mounted so the manifest cache and tokens persist.
    ghostgpt_home: Path = Path.home() / ".ghostgpt"

    # FastAPI backend (backend/main.py) options — irrelevant to the CLI.
    # Set CORS_ORIGIN to a frontend's origin (e.g. https://my-ghost.app) to let a
    # separately-hosted frontend call this server; empty = same-origin only.
    cors_origin: str = ""
    # Where /auth/callback sends the user after login. Empty = same-origin (the
    # SPA this server serves). Set it to a separately-hosted frontend's origin
    # (usually the same value as CORS_ORIGIN) and the callback redirects there
    # with the auth payload in the URL fragment instead.
    frontend_origin: str = ""
    # When set, POST /api/chat requires a matching X-GhostGPT-Key header. Set it
    # on any PUBLICLY reachable server — every chat turn spends the operator's
    # OpenAI money, and a Bungie token alone shouldn't unlock that. Empty (the
    # default) means no caller auth: right for loopback-only/personal servers.
    server_api_key: str = ""
    # /api/ask normally answers loopback callers only (it acts as the machine
    # owner's account). Docker NAT makes even the host's own requests arrive from
    # the bridge network, so the compose file sets ASK_ALLOW_PRIVATE=1 and binds
    # the published port to 127.0.0.1 — private-range callers are then allowed.
    ask_allow_private: bool = False

    # Bulk-transfer pacing — keeps us under Bungie's per-endpoint rate limits.
    transfer_delay_seconds: float = 1.0
    transfer_max_retries: int = 4


settings = Settings()  # type: ignore[call-arg]
