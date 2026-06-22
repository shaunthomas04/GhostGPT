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

from firebase_functions import https_fn, options
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import MemorySaver

from ghostgpt.agent import create_agent
from ghostgpt.bungie_service import BungieService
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

    reply = ""
    tool_calls: list[str] = []
    for msg in result["messages"]:
        if isinstance(msg, AIMessage):
            if msg.tool_calls:
                tool_calls.extend(tc["name"] for tc in msg.tool_calls)
            if msg.content:
                reply = str(msg.content)

    return {"reply": reply or "(no response)", "tool_calls": tool_calls}


@https_fn.on_request(
    secrets=_SECRETS,
    memory=options.MemoryOption.GB_1,
    timeout_sec=300,
)
def chat(req: https_fn.Request) -> https_fn.Response:
    """Single conversational turn with the GhostGPT agent.

    POST a JSON body with ``message`` and the caller's Bungie tokens (see module
    docstring). Returns ``{"reply": ..., "tool_calls": [...]}``.
    """
    if req.method != "POST":
        return https_fn.Response("Use POST.", status=405)

    body = req.get_json(silent=True) or {}
    message = body.get("message")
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
        return https_fn.Response(
            f"Missing required field(s): {', '.join(missing)}", status=400
        )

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
    except Exception as exc:  # surface a clean error rather than a 500 stack trace
        return https_fn.Response(
            f"Agent error: {exc or type(exc).__name__}", status=502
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
