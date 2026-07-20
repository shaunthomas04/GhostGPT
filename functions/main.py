"""Firebase Cloud Functions that expose the GhostGPT agent over HTTP.

These functions wrap the LangGraph agent (`ghostgpt.agent.create_agent`) so it can
be driven from a web or mobile client instead of the terminal REPL.

The expensive, reusable pieces — the Destiny manifest and the agent graph — are
cached at module scope so warm function instances skip the cold-start work.

AUTH MODEL
----------
Bungie OAuth is interactive (it needs a browser + redirect), so it cannot run
inside a stateless function the way the CLI does. Instead the *client* performs
the OAuth dance and sends its Bungie tokens with each request. The function
never persists tokens; it builds a short-lived ``BungieService`` per call.

A request body looks like::

    {
        "message": "where is my Fatebringer?",
        "thread_id": "user-1234",            # optional; enables conversation memory
        "access_token": "<bungie oauth access token>",
        "membership_type": 3,
        "membership_id": "4611686018..."
    }

For multi-instance / cross-cold-start conversation memory and token storage,
swap the in-process ``MemorySaver`` and per-request service for a Firestore- or
Redis-backed checkpointer and token store. See README.md.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any

# OPENAI_API_KEY and BUNGIE_API_KEY are provided by Firebase Secret Manager and
# injected as env vars at runtime. Seed placeholders BEFORE importing anything
# from ghostgpt, because ghostgpt.config.Settings() runs at import and requires
# them — during Firebase's deploy-time discovery the secrets aren't present yet.
# setdefault is a no-op at runtime since Cloud Run has already set the real
# values, so the secret is always what's actually used.
os.environ.setdefault("OPENAI_API_KEY", "placeholder-discovery-only")
os.environ.setdefault("BUNGIE_API_KEY", "placeholder-discovery-only")
os.environ.setdefault("BUNGIE_CLIENT_ID", "placeholder-discovery-only")
os.environ.setdefault("BUNGIE_CLIENT_SECRET", "placeholder-discovery-only")

import secrets as secretsmod

from firebase_functions import https_fn, options
from langgraph.checkpoint.memory import MemorySaver

from ghostgpt.agent_service import exchange_code, poll_snapshot, refresh_tokens, run_turn
from ghostgpt.bungie_service import BungieAPIError
from ghostgpt.config import settings
from ghostgpt.manifest import ManifestService

# ── Module-scope caches (reused across warm invocations) ──────────────────────
# The manifest is large and slow to load, so we load it once per instance.
_manifest: ManifestService | None = None
_manifest_lock = asyncio.Lock()

# In-process conversation memory. Persists only while an instance stays warm and
# is NOT shared across instances. Fine for a scaffold / single-instance dev;
# replace with a durable checkpointer for production. Keyed implicitly by
# thread_id inside LangGraph's config.
_checkpointer = MemorySaver()

# Secrets are surfaced as environment variables, which pydantic-settings reads
# automatically in ghostgpt.config.Settings.
_SECRETS = ["OPENAI_API_KEY", "BUNGIE_API_KEY"]


def _seed_manifest_cache(cache_dir: Path) -> None:
    """Copy the bundled parsed-manifest seed (manifest_seed/, refreshed by
    sync_package.sh at deploy) into the instance's writable cache dir, so a cold
    start reads ~3.5 MB locally instead of downloading and parsing Bungie's raw
    tables (~150 MB, minutes). Cache files are named by manifest version and
    ManifestService version-checks against Bungie before using them, so a seed
    older than the live manifest is simply ignored — never stale data."""
    seed_dir = Path(__file__).parent / "manifest_seed"
    if not seed_dir.is_dir():
        return
    cache_dir.mkdir(parents=True, exist_ok=True)
    for seed in seed_dir.glob("*.json"):
        target = cache_dir / seed.name
        if not target.exists():
            shutil.copyfile(seed, target)


def _error(message: str, code: str, status: int) -> https_fn.Response:
    """A consistent JSON error envelope: {"error": ..., "code": ...}.

    The `code` lets the frontend branch (e.g. auth_expired -> re-login) without
    string-matching the human-readable message.
    """
    return https_fn.Response(
        json.dumps({"error": message, "code": code}),
        status=status,
        mimetype="application/json",
    )


async def _get_manifest() -> ManifestService:
    """Load (once) and return the shared Destiny manifest."""
    global _manifest
    if _manifest is None:
        async with _manifest_lock:
            if _manifest is None:
                cache_dir = settings.ghostgpt_home / "manifest"
                _seed_manifest_cache(cache_dir)
                manifest = ManifestService(settings.bungie_api_key, cache_dir)
                await manifest.load()
                _manifest = manifest
    return _manifest


# The agent-access logic (shape a turn, run a turn, poll a checkpointed turn,
# exchange an OAuth code) is shared with the FastAPI backend via
# ghostgpt.agent_service, so the two HTTP surfaces can't drift.


async def _serve_turn(
    message: str,
    thread_id: str,
    access_token: str,
    membership_type: int,
    membership_id: str,
) -> dict[str, Any]:
    """Load the shared manifest and run one agent turn (see agent_service)."""
    return await run_turn(
        await _get_manifest(),
        _checkpointer,
        message=message,
        thread_id=thread_id,
        access_token=access_token,
        membership_type=membership_type,
        membership_id=membership_id,
    )


@https_fn.on_request(
    secrets=_SECRETS,
    # The Destiny manifest (~150 MB, 36k items) is parsed into memory and peaks
    # over 1 GB, so 2 GB is needed to avoid OOM kills.
    memory=options.MemoryOption.GB_2,
    # Gen2 HTTP max. Only reachable when the frontend calls this function's
    # run.app URL directly (VITE_CHAT_URL) — the Firebase Hosting rewrite cuts
    # every response at ~60s regardless of this value.
    timeout_sec=3600,
    # Direct (cross-origin) calls need CORS; auth rides in the JSON body, never
    # cookies, so a wildcard origin exposes nothing a caller doesn't already hold.
    cors=options.CorsOptions(cors_origins="*", cors_methods=["post"]),
    # Cap fan-out so a burst (or abuse) can't spin up unbounded instances and
    # run up OpenAI/compute spend.
    max_instances=3,
)
def chat(req: https_fn.Request) -> https_fn.Response:
    """Single conversational turn with the GhostGPT agent.

    POST a JSON body with ``message`` and the caller's Bungie tokens (see module
    docstring). Returns ``{"reply": ..., "tool_calls": [...]}``.
    """
    if req.method != "POST":
        return _error("Use POST.", "method", 405)

    body = req.get_json(silent=True) or {}
    message = body.get("message")

    # Result recovery: `{"poll": true, "message", "thread_id"}` reads the thread's
    # checkpointed state instead of running a turn — used by the frontend after the
    # Hosting proxy cut a long-running response. Needs no Bungie tokens (no API
    # calls happen) and must hit the SAME function so it can see this instance's
    # in-process MemorySaver.
    if body.get("poll"):
        thread = body.get("thread_id")
        if not message or not thread:
            return _error("poll requires message and thread_id.", "bad_request", 400)
        return https_fn.Response(
            json.dumps(poll_snapshot(_checkpointer, str(thread), str(message))),
            status=200,
            mimetype="application/json",
        )

    access_token = body.get("access_token")
    membership_type = body.get("membership_type")
    membership_id = body.get("membership_id")

    missing = [
        name
        for name, value in (
            ("message", message),
            ("access_token", access_token),
            ("membership_type", membership_type),
            ("membership_id", membership_id),
        )
        if value in (None, "")
    ]
    if missing:
        return _error(f"Missing required field(s): {', '.join(missing)}.", "bad_request", 400)

    thread_id = body.get("thread_id") or "stateless"

    try:
        result = asyncio.run(
            _serve_turn(
                message=message,
                thread_id=thread_id,
                access_token=access_token,
                membership_type=int(membership_type),
                membership_id=str(membership_id),
            )
        )
    except BungieAPIError as exc:
        # An expired/invalid Bungie token surfaces as a 401/403 — tell the client
        # to re-authenticate rather than showing a cryptic upstream error.
        if exc.status in (401, 403):
            return _error(
                "Your Bungie session expired — reconnect to keep going, Guardian.",
                "auth_expired",
                401,
            )
        if exc.is_throttled:
            return _error(
                "Bungie is rate-limiting us. Give it a few seconds and try again.",
                "rate_limited",
                503,
            )
        return _error(f"Bungie ran into a problem: {exc}", "bungie", 502)
    except Exception as exc:  # any other failure: clean message, never a raw 500
        return _error(
            f"Something glitched on my end: {exc or type(exc).__name__}", "agent", 502
        )

    return https_fn.Response(
        json.dumps(result), status=200, mimetype="application/json"
    )


@https_fn.on_request()
def health(_req: https_fn.Request) -> https_fn.Response:
    """Liveness probe — does not touch Bungie or the LLM."""
    return https_fn.Response(
        json.dumps({"status": "ok", "service": "ghostgpt-agent"}),
        status=200,
        mimetype="application/json",
    )


# ── Bungie OAuth (server-side) ────────────────────────────────────────────────
# The token exchange needs the client secret, which must never reach the browser.
# `authlogin` redirects to Bungie; Bungie redirects back to `authcallback`, which
# exchanges the code and hands the access token to the SPA. The frontend only
# ever navigates to /auth/login — it never sees the client id/secret or the
# Cloud Run URLs (Firebase Hosting rewrites map /auth/** to these functions).
BUNGIE_AUTH_URL = "https://www.bungie.net/en/OAuth/Authorize"
_OAUTH_SECRETS = ["BUNGIE_API_KEY", "BUNGIE_CLIENT_ID", "BUNGIE_CLIENT_SECRET"]
# Firebase Hosting strips every incoming cookie EXCEPT one named `__session`
# before proxying to a function, so the CSRF state cookie must use that name.
_STATE_COOKIE = "__session"


def _read_cookie(header: str, name: str) -> str:
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key == name:
            return value
    return ""


@https_fn.on_request(secrets=_OAUTH_SECRETS)
def authlogin(_req: https_fn.Request) -> https_fn.Response:
    """Start the Bungie OAuth flow with a CSRF state cookie."""
    state = secretsmod.token_hex(16)
    url = (
        f"{BUNGIE_AUTH_URL}?client_id={settings.bungie_client_id}"
        f"&response_type=code&state={state}"
    )
    resp = https_fn.Response("", status=302)
    resp.headers["Location"] = url
    # Cache-Control: private is required for Hosting to forward the __session cookie.
    resp.headers["Cache-Control"] = "private, no-store"
    resp.headers["Set-Cookie"] = (
        f"{_STATE_COOKIE}={state}; Path=/; Max-Age=600; "
        "HttpOnly; Secure; SameSite=Lax"
    )
    return resp


@https_fn.on_request(secrets=_OAUTH_SECRETS)
def authcallback(req: https_fn.Request) -> https_fn.Response:
    """Finish OAuth: validate state, exchange the code, hand tokens to the SPA.

    Returns a tiny HTML page that stashes the auth payload in sessionStorage and
    redirects to the app root — so the token never lands in the URL or history.
    """
    code = req.args.get("code")
    state = req.args.get("state")
    expected = _read_cookie(req.headers.get("Cookie", ""), _STATE_COOKIE)

    if not code or not state or not expected or not secretsmod.compare_digest(state, expected):
        return https_fn.Response("Invalid OAuth state — try connecting again.", status=400)

    try:
        payload = asyncio.run(exchange_code(code))
    except Exception as exc:
        return https_fn.Response(f"Bungie auth failed: {exc or type(exc).__name__}", status=502)

    # localStorage (not sessionStorage) so the session survives closed tabs —
    # Disconnect (or a failed refresh) clears it.
    # Double json.dumps -> a safely-escaped JS string literal.
    js_literal = json.dumps(json.dumps(payload))
    html = (
        "<!doctype html><meta charset=utf-8><title>Connecting…</title>"
        "<body style='background:#0a0b0d;color:#e7e9ee;font:15px system-ui;"
        "display:grid;place-items:center;height:100vh'>Connecting…"
        f"<script>localStorage.setItem('ghostgpt_auth',{js_literal});"
        "location.replace('/');</script>"
    )
    resp = https_fn.Response(html, status=200, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-store"
    # Clear the state cookie now that it's been used.
    resp.headers["Set-Cookie"] = f"{_STATE_COOKIE}=; Path=/; Max-Age=0"
    return resp


@https_fn.on_request(secrets=_OAUTH_SECRETS)
def authrefresh(req: https_fn.Request) -> https_fn.Response:
    """Trade a Bungie refresh token for a fresh auth payload, so a returning
    visitor skips the login redirect. 401 when the token is expired/revoked —
    the client falls back to a normal login."""
    if req.method != "POST":
        return _error("Use POST.", "method", 405)
    body = req.get_json(silent=True) or {}
    token = body.get("refresh_token")
    if not token or not isinstance(token, str):
        return _error("refresh_token required.", "bad_request", 400)
    try:
        payload = asyncio.run(refresh_tokens(token))
    except Exception:
        return _error(
            "Refresh rejected — reconnect your Bungie account.", "auth_expired", 401
        )
    resp = https_fn.Response(
        json.dumps(payload), status=200, mimetype="application/json"
    )
    resp.headers["Cache-Control"] = "private, no-store"
    return resp
