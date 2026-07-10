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

import httpx
from firebase_functions import https_fn, options
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from ghostgpt.agent import create_agent, lookup_payloads
from ghostgpt.bungie_service import BungieAPIError, BungieService
from ghostgpt.config import settings
from ghostgpt.inventory import SessionContext
from ghostgpt.manifest import ManifestService
from ghostgpt.tools import create_tools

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
                manifest = ManifestService(
                    settings.bungie_api_key, settings.ghostgpt_home / "manifest"
                )
                await manifest.load()
                _manifest = manifest
    return _manifest


def _shape_result(messages: list[Any]) -> dict[str, Any]:
    """Turn a turn's message list into the JSON the frontend renders."""
    reply = ""
    tool_calls: list[str] = []
    for msg in messages:
        if isinstance(msg, AIMessage):
            if msg.tool_calls:
                tool_calls.extend(tc["name"] for tc in msg.tool_calls)
            if msg.content:
                reply = str(msg.content)

    # Activity-lookup turns carry structured payload(s) the UI renders as cards,
    # alongside the assistant's natural-language take. When a lookup ran the card is
    # the primary answer, so an empty narration is fine — don't force "(no response)".
    lookups = lookup_payloads(messages)
    if not reply:
        reply = "" if lookups else "(no response)"

    return {"reply": reply, "tool_calls": tool_calls, "lookups": lookups}


async def _run_turn(
    message: str,
    thread_id: str,
    access_token: str,
    membership_type: int,
    membership_id: str,
) -> dict[str, Any]:
    """Run a single agent turn and return Ghost's reply plus any tools it used."""
    manifest = await _get_manifest()

    async with BungieService(access_token, settings.bungie_api_key) as service:
        ctx = SessionContext(
            service=service,
            manifest=manifest,
            membership_type=membership_type,
            membership_id=membership_id,
        )
        tools = create_tools(ctx)
        agent = create_agent(tools, checkpointer=_checkpointer)
        config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}

        result = await agent.ainvoke(
            {"messages": [HumanMessage(content=message)]}, config
        )

    return _shape_result(result["messages"])


def _poll_snapshot(thread_id: str, message: str) -> dict[str, Any]:
    """The state of a thread's LATEST turn without running anything, for result
    recovery after a Hosting proxy timeout: Hosting cuts the response at ~60s,
    but the function keeps running (timeout_sec=300) and checkpoints the finished
    turn — so the frontend polls this until the answer is ready.

    Returns status "done" (+ the shaped reply), "pending" (turn still running),
    or "unknown" (this instance has no memory of the thread — cold start or a
    different instance; MemorySaver is per-instance, see module docstring)."""
    checkpoint = _checkpointer.get({"configurable": {"thread_id": thread_id}})
    if checkpoint is None:
        return {"status": "unknown"}
    messages = (checkpoint.get("channel_values") or {}).get("messages") or []
    human_indices = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not human_indices:
        return {"status": "unknown"}
    last_human = human_indices[-1]
    # Only report the turn the caller is waiting on — if the latest checkpointed
    # human message isn't theirs, their turn hasn't been checkpointed yet.
    if str(messages[last_human].content) != message:
        return {"status": "pending"}
    turn = messages[last_human:]
    last = turn[-1]
    # A finished turn ends with an assistant message that requests no tools
    # (either the final answer, or the narration that follows a lookup).
    if isinstance(last, AIMessage) and not getattr(last, "tool_calls", None):
        return {"status": "done", **_shape_result(turn)}
    return {"status": "pending"}


@https_fn.on_request(
    secrets=_SECRETS,
    # The Destiny manifest (~150 MB, 36k items) is parsed into memory and peaks
    # over 1 GB, so 2 GB is needed to avoid OOM kills.
    memory=options.MemoryOption.GB_2,
    timeout_sec=300,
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
            json.dumps(_poll_snapshot(str(thread), str(message))),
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
            _run_turn(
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
BUNGIE_TOKEN_URL = "https://www.bungie.net/platform/app/oauth/token/"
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


async def _exchange_code(code: str) -> dict[str, Any]:
    """Exchange an auth code for tokens and resolve the Destiny membership."""
    async with httpx.AsyncClient() as client:
        r = await client.post(
            BUNGIE_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "client_id": settings.bungie_client_id,
                "client_secret": settings.bungie_client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        r.raise_for_status()
        token_data = r.json()

    access_token = token_data["access_token"]
    async with BungieService(access_token, settings.bungie_api_key) as service:
        memberships = await service.get_memberships()

    all_memberships = memberships.get("destinyMemberships", [])
    primary_id = memberships.get("primaryMembershipId")
    membership = None
    if primary_id:
        membership = next(
            (m for m in all_memberships if m["membershipId"] == primary_id), None
        )
    if not membership and all_memberships:
        membership = all_memberships[0]
    if not membership:
        raise RuntimeError("No Destiny 2 membership found on this account.")

    return {
        "access_token": access_token,
        "membership_type": membership["membershipType"],
        "membership_id": membership["membershipId"],
        "display_name": membership.get("bungieGlobalDisplayName", "Guardian"),
    }


@https_fn.on_request(secrets=_OAUTH_SECRETS)
def authcallback(req: https_fn.Request) -> https_fn.Response:
    """Finish OAuth: validate state, exchange the code, hand tokens to the SPA.

    Returns a tiny HTML page that stashes the auth payload in sessionStorage and
    redirects to the app root — so the token never lands in the URL or history.
    """
    code = req.args.get("code")
    state = req.args.get("state")
    expected = _read_cookie(req.headers.get("Cookie", ""), _STATE_COOKIE)

    if not code or not state or state != expected:
        return https_fn.Response("Invalid OAuth state — try connecting again.", status=400)

    try:
        payload = asyncio.run(_exchange_code(code))
    except Exception as exc:
        return https_fn.Response(f"Bungie auth failed: {exc or type(exc).__name__}", status=502)

    # Double json.dumps -> a safely-escaped JS string literal.
    js_literal = json.dumps(json.dumps(payload))
    html = (
        "<!doctype html><meta charset=utf-8><title>Connecting…</title>"
        "<body style='background:#0a0b0d;color:#e7e9ee;font:15px system-ui;"
        "display:grid;place-items:center;height:100vh'>Connecting…"
        f"<script>sessionStorage.setItem('ghostgpt_auth',{js_literal});"
        "location.replace('/');</script>"
    )
    resp = https_fn.Response(html, status=200, mimetype="text/html")
    resp.headers["Cache-Control"] = "private, no-store"
    # Clear the state cookie now that it's been used.
    resp.headers["Set-Cookie"] = f"{_STATE_COOKIE}=; Path=/; Max-Age=0"
    return resp
