"""GhostGPT FastAPI backend.

The self-hosted counterpart to the Firebase Cloud Functions (functions/main.py):
same routes, same request/response contracts, same error envelope — so the web
client (web/) works against either without changes. The agent-access logic is
shared via ghostgpt.agent_service, so the two surfaces can't drift.

Routes (mirroring firebase.json's hosting rewrites):

    POST /api/chat       one agent turn, or {"poll": true} result recovery
    GET  /api/health     liveness probe
    GET  /auth/login     start Bungie OAuth (CSRF state cookie)
    GET  /auth/callback  finish OAuth, hand tokens to the SPA
    POST /auth/refresh   trade a refresh token for a fresh auth payload
    /*                   the built SPA (web/dist), when present

Run from the repo root (so the `ghostgpt` package imports):

    uvicorn backend.main:app --reload

AUTH MODEL — identical to the functions: the client performs OAuth and sends its
Bungie tokens with each request; the server never persists them and builds a
short-lived BungieService per call. Conversation memory is an in-process
MemorySaver keyed by thread_id — hence ONE worker (an accepted constraint; no
databases, by owner decision).
"""

from __future__ import annotations

import asyncio
import ipaddress
import secrets
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.memory import MemorySaver
from pydantic import BaseModel

from ghostgpt.agent_service import exchange_code, poll_snapshot, refresh_tokens, run_turn
from ghostgpt.bungie_service import BungieAPIError
from ghostgpt.config import settings
from ghostgpt.manifest import ManifestService

BUNGIE_AUTH_URL = "https://www.bungie.net/en/OAuth/Authorize"
_STATE_COOKIE = "ghostgpt_oauth_state"
_SPA_DIST = Path(__file__).resolve().parent.parent / "web" / "dist"

# Interactive API docs live under /api so they can't collide with SPA routes.
app = FastAPI(
    title="ghostgpt-agent",
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)

# Same-origin by default (the server serves the SPA itself). A separately-hosted
# frontend needs CORS_ORIGIN set to its origin — see .env.example.
if settings.cors_origin:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[settings.cors_origin],
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

# ── Process-wide shared state (mirrors the functions' module scope) ───────────
# The manifest is large and slow to load, so it's loaded once, lazily — the
# first chat pays it (like a function cold start); health/poll never do.
_manifest: ManifestService | None = None
_manifest_lock = asyncio.Lock()

# In-process conversation memory, keyed by thread_id inside LangGraph's config.
_checkpointer = MemorySaver()


async def _get_manifest() -> ManifestService:
    global _manifest
    if _manifest is None:
        async with _manifest_lock:
            if _manifest is None:
                manifest = ManifestService(
                    settings.bungie_api_key, settings.ghostgpt_home / "manifest"
                )
                await manifest.load()
                _manifest = manifest
    return _manifest


def _error(message: str, code: str, status: int) -> JSONResponse:
    """The shared JSON error envelope: {"error", "code"} — same as the functions,
    so web/src/api.ts branches identically against either backend."""
    return JSONResponse({"error": message, "code": code}, status_code=status)


# ── Chat ──────────────────────────────────────────────────────────────────────


class ChatRequest(BaseModel):
    """POST /api/chat body. Loose on purpose (everything optional) so missing
    fields produce the functions' friendly 400 envelope, not FastAPI's 422."""

    message: str | None = None
    thread_id: str | None = None
    access_token: str | None = None
    membership_type: int | None = None
    membership_id: str | None = None
    poll: bool = False


@app.post("/api/chat")
async def chat(body: ChatRequest, request: Request) -> JSONResponse:
    """Single conversational turn with the GhostGPT agent — or, with
    {"poll": true}, read back a finished turn after a proxy timeout."""
    # Caller auth for publicly-reachable servers: when SERVER_API_KEY is set,
    # every /api/chat call (poll included — it can read conversations) must
    # present it. Loopback-only personal servers leave it unset.
    if settings.server_api_key and request.headers.get("X-GhostGPT-Key") != settings.server_api_key:
        return _error("This server requires an API key (X-GhostGPT-Key).", "bad_api_key", 401)

    if body.poll:
        if not body.message or not body.thread_id:
            return _error("poll requires message and thread_id.", "bad_request", 400)
        return JSONResponse(poll_snapshot(_checkpointer, body.thread_id, body.message))

    missing = [
        name
        for name, value in (
            ("message", body.message),
            ("access_token", body.access_token),
            ("membership_type", body.membership_type),
            ("membership_id", body.membership_id),
        )
        if value in (None, "")
    ]
    if missing:
        return _error(f"Missing required field(s): {', '.join(missing)}.", "bad_request", 400)

    try:
        result = await run_turn(
            await _get_manifest(),
            _checkpointer,
            message=str(body.message),
            thread_id=body.thread_id or "stateless",
            access_token=str(body.access_token),
            membership_type=int(body.membership_type or 0),
            membership_id=str(body.membership_id),
        )
    except BungieAPIError as exc:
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

    return JSONResponse(result)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    """Liveness probe — does not touch Bungie or the LLM."""
    return {"status": "ok", "service": "ghostgpt-agent"}


@app.get("/api/devsession")
async def devsession(request: Request) -> Response:
    """LOCAL-ONLY dev bridge: the CLI's saved Bungie session as an auth payload
    the web app can adopt — so local frontend development gets real data without
    a browser OAuth round-trip (which Bungie's HTTPS-redirect rule blocks on
    plain-http localhost). Same caller guard as /api/ask: this hands out the
    machine owner's session and must never be reachable remotely."""
    caller = request.client.host if request.client else ""
    if not ask_caller_allowed(caller, settings.ask_allow_private):
        return PlainTextResponse("devsession is local-only.", status_code=403)

    from ghostgpt.auth import is_token_expired, load_tokens, refresh_access_token

    tokens = load_tokens()
    if tokens is None:
        return _error(
            "No saved Bungie session — run `python -m ghostgpt.cli` once to log in.",
            "no_session",
            503,
        )
    if is_token_expired(tokens):
        try:
            tokens = await refresh_access_token(tokens)
        except Exception:
            return _error(
                "Couldn't refresh the Bungie session — run `python -m ghostgpt.cli` to re-auth.",
                "no_session",
                503,
            )
    return JSONResponse({
        "access_token": tokens["access_token"],
        "membership_type": tokens["membership_type"],
        "membership_id": tokens["membership_id"],
        "display_name": tokens.get("display_name", "Guardian"),
    })


def ask_caller_allowed(host: str, allow_private: bool) -> bool:
    """Whether a caller address may use /api/ask (which answers as the machine
    owner's account). Loopback always; private-range addresses only when
    ASK_ALLOW_PRIVATE is set — needed inside Docker, where the host's own
    requests arrive from the bridge network (pair it with a loopback-bound
    published port so nothing non-local can connect at all)."""
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    return allow_private and addr.is_private


@app.get("/api/ask")
async def ask(request: Request, q: str, thread: str = "browser") -> Response:
    """Browser convenience for LOCAL use: type a question straight into the
    address bar and read Ghost's answer as plain text —

        http://127.0.0.1:8000/api/ask?q=who was in my last raid

    Uses the Bungie session the CLI saved (~/.ghostgpt/tokens.json), refreshing
    it when expired — no tokens in the URL, nothing to paste. Repeated asks share
    the "browser" conversation thread (override with &thread=...), so follow-ups
    like "how good is the second player?" work. Refuses non-local callers:
    it answers as YOUR account, so it must never be exposed on a public bind."""
    caller = request.client.host if request.client else ""
    if not ask_caller_allowed(caller, settings.ask_allow_private):
        return PlainTextResponse("ask is local-only.", status_code=403)

    from ghostgpt.auth import is_token_expired, load_tokens, refresh_access_token

    tokens = load_tokens()
    if tokens is None:
        return PlainTextResponse(
            "No saved Bungie session — run `python -m ghostgpt.cli` once to log in.",
            status_code=503,
        )
    if is_token_expired(tokens):
        try:
            tokens = await refresh_access_token(tokens)
        except Exception:
            return PlainTextResponse(
                "Couldn't refresh the Bungie session — run `python -m ghostgpt.cli` to re-auth.",
                status_code=503,
            )

    try:
        result = await run_turn(
            await _get_manifest(),
            _checkpointer,
            message=q,
            thread_id=thread,
            access_token=tokens["access_token"],
            membership_type=int(tokens["membership_type"]),
            membership_id=str(tokens["membership_id"]),
        )
    except BungieAPIError as exc:
        return PlainTextResponse(f"Bungie ran into a problem: {exc}", status_code=502)
    except Exception as exc:
        return PlainTextResponse(
            f"Something glitched: {exc or type(exc).__name__}", status_code=502
        )

    # Terminal-style rendering: lookup summaries (the card data) first, then
    # Ghost's prose take — same composition as the CLI.
    parts = [
        str(lk["summary"])
        for lk in result["lookups"]
        if isinstance(lk, dict) and lk.get("summary")
    ]
    if result["reply"]:
        parts.append(str(result["reply"]))
    header = f"[tools: {', '.join(result['tool_calls'])}]\n\n" if result["tool_calls"] else ""
    return PlainTextResponse(header + ("\n\n".join(parts) or "(no response)"))


# ── Bungie OAuth (server-side; the client never sees the client secret) ───────


@app.get("/auth/login")
async def auth_login() -> RedirectResponse:
    """Start the Bungie OAuth flow with a CSRF state cookie."""
    state = secrets.token_hex(16)
    url = (
        f"{BUNGIE_AUTH_URL}?client_id={settings.bungie_client_id}"
        f"&response_type=code&state={state}"
    )
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie(
        _STATE_COOKIE, state, max_age=600, httponly=True, secure=True, samesite="lax"
    )
    return resp


@app.get("/auth/callback")
async def auth_callback(request: Request) -> Response:
    """Finish OAuth: validate state, exchange the code, hand tokens to the SPA
    via sessionStorage — so the token never lands in the URL or history."""
    import json as jsonmod

    code = request.query_params.get("code")
    state = request.query_params.get("state")
    expected = request.cookies.get(_STATE_COOKIE, "")

    if not code or not state or state != expected:
        return HTMLResponse("Invalid OAuth state — try connecting again.", status_code=400)

    try:
        payload = await exchange_code(code)
    except Exception as exc:
        return HTMLResponse(
            f"Bungie auth failed: {exc or type(exc).__name__}", status_code=502
        )

    # Separately-hosted frontend: hand the payload over in the URL FRAGMENT
    # (never sent to servers, never logged); auth.ts adopts and scrubs it.
    if settings.frontend_origin:
        from urllib.parse import quote

        fragment = quote(jsonmod.dumps(payload))
        resp = RedirectResponse(
            f"{settings.frontend_origin.rstrip('/')}/#ghostgpt_auth={fragment}",
            status_code=302,
        )
        resp.headers["Cache-Control"] = "private, no-store"
        resp.delete_cookie(_STATE_COOKIE)
        return resp

    # Same-origin frontend (served by this server): stash in localStorage so the
    # session survives closed tabs — Disconnect (or a failed refresh) clears it.
    # Double json.dumps -> a safely-escaped JS string literal.
    js_literal = jsonmod.dumps(jsonmod.dumps(payload))
    html = (
        "<!doctype html><meta charset=utf-8><title>Connecting…</title>"
        "<body style='background:#0a0b0d;color:#e7e9ee;font:15px system-ui;"
        "display:grid;place-items:center;height:100vh'>Connecting…"
        f"<script>localStorage.setItem('ghostgpt_auth',{js_literal});"
        "location.replace('/');</script>"
    )
    resp = HTMLResponse(html)
    resp.delete_cookie(_STATE_COOKIE)
    return resp


@app.post("/auth/refresh")
async def auth_refresh(request: Request) -> Response:
    """Trade a Bungie refresh token for a fresh auth payload, so a returning
    visitor skips the login redirect. 401 when the token is expired/revoked —
    the client falls back to a normal login."""
    body = await request.json()
    token = body.get("refresh_token") if isinstance(body, dict) else None
    if not token or not isinstance(token, str):
        return JSONResponse({"error": "refresh_token required."}, status_code=400)
    try:
        payload = await refresh_tokens(token)
    except Exception:
        return JSONResponse(
            {"error": "Refresh rejected — reconnect your Bungie account."},
            status_code=401,
        )
    return JSONResponse(payload)


# ── SPA ───────────────────────────────────────────────────────────────────────
# Serve the built web app when it exists, making `uvicorn backend.main:app` a
# complete single-process deployment. Mounted LAST so /api/* and /auth/* win.
if _SPA_DIST.is_dir():
    app.mount("/", StaticFiles(directory=_SPA_DIST, html=True), name="spa")
