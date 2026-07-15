"""Framework-agnostic glue between an HTTP surface and the GhostGPT agent.

Two HTTP frontends expose the SAME contract — the Firebase Cloud Function
(functions/main.py) and the FastAPI app (backend/main.py):

    POST /api/chat   {message, thread_id, access_token, membership_type,
                      membership_id}            -> {reply, tool_calls, lookups}
    POST /api/chat   {poll: true, message, thread_id}
                      -> {status: done|pending|unknown, ...reply fields}

This module owns the shared pieces so the two can't drift: shaping a turn's
messages into the JSON the web client renders, running one agent turn against a
per-request BungieService, reading a thread's checkpointed state back out for
post-timeout result recovery, and the Bungie OAuth code exchange. The HTTP
layers own only transport concerns (routing, status codes, cookies).
"""

import time
from collections import OrderedDict
from typing import Any

import httpx
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver

from ghostgpt.agent import create_agent, lookup_payloads
from ghostgpt.bungie_service import BungieService
from ghostgpt.config import settings
from ghostgpt.inventory import SessionContext
from ghostgpt.manifest import ManifestService
from ghostgpt.tools import create_tools

BUNGIE_TOKEN_URL = "https://www.bungie.net/platform/app/oauth/token/"

# ── Per-thread tool-session cache ─────────────────────────────────────────────
# Each HTTP request builds a fresh SessionContext, so without this the scouted
# roster and per-player report caches die between turns — a follow-up like
# "rank them" would re-scout and could land on a DIFFERENT (newer) activity
# than the one the user was talking about. The LLM's conversation memory
# survives via the checkpointer; this is its tool-layer counterpart, keyed by
# the same thread_id. In-process on purpose (no databases): entries expire
# after a TTL and the map is capped LRU-style.

# The SessionContext fields that carry cross-turn scouting state. Inventory
# state (characters/item_index) is deliberately NOT cached — it must be fresh
# per turn because transfers change it.
SESSION_STATE_ATTRS: tuple[str, ...] = (
    "last_scout",
    "fireteam",
    "player_analyses",
    "raid_reports",
    "dungeon_reports",
    "trials_reports",
    "crucible_reports",
    "competitive_reports",
    "iron_banner_reports",
    "gambit_reports",
    "nightfall_reports",
    "player_aggregates",
)

SESSION_TTL_SECONDS = 30 * 60.0  # a chat pause longer than this starts fresh
SESSION_CAP = 200                # max concurrently-remembered threads

_session_states: OrderedDict[str, tuple[float, dict[str, Any]]] = OrderedDict()


def restore_session(ctx: SessionContext, thread_id: str, now: float | None = None) -> None:
    """Load the thread's cached scouting state into a fresh SessionContext (no-op
    for unknown/expired threads)."""
    now = time.monotonic() if now is None else now
    entry = _session_states.get(thread_id)
    if entry is None:
        return
    saved_at, state = entry
    if now - saved_at > SESSION_TTL_SECONDS:
        del _session_states[thread_id]
        return
    for attr in SESSION_STATE_ATTRS:
        setattr(ctx, attr, state[attr])


def save_session(ctx: SessionContext, thread_id: str, now: float | None = None) -> None:
    """Remember the thread's scouting state for its next turn, evicting expired
    entries and the oldest thread when over the cap."""
    now = time.monotonic() if now is None else now
    _session_states.pop(thread_id, None)
    _session_states[thread_id] = (
        now,
        {attr: getattr(ctx, attr) for attr in SESSION_STATE_ATTRS},
    )
    for tid in [t for t, (ts, _) in _session_states.items() if now - ts > SESSION_TTL_SECONDS]:
        del _session_states[tid]
    while len(_session_states) > SESSION_CAP:
        _session_states.popitem(last=False)


def shape_result(messages: list[Any]) -> dict[str, Any]:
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


async def run_turn(
    manifest: ManifestService,
    checkpointer: BaseCheckpointSaver,
    *,
    message: str,
    thread_id: str,
    access_token: str,
    membership_type: int,
    membership_id: str,
) -> dict[str, Any]:
    """Run a single agent turn and return Ghost's reply plus any tools it used.
    The BungieService is per-request (the caller's token); the manifest and the
    checkpointer are the process-wide shared pieces."""
    async with BungieService(access_token, settings.bungie_api_key) as service:
        ctx = SessionContext(
            service=service,
            manifest=manifest,
            membership_type=membership_type,
            membership_id=membership_id,
        )
        # Carry the thread's scouting state across HTTP turns, so follow-ups
        # ("rank them", "how good is the second player?") talk about the SAME
        # roster instead of re-scouting.
        restore_session(ctx, thread_id)
        tools = create_tools(ctx)
        agent = create_agent(tools, checkpointer=checkpointer)
        config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}

        result = await agent.ainvoke(
            {"messages": [HumanMessage(content=message)]}, config
        )
        save_session(ctx, thread_id)

    return shape_result(result["messages"])


def poll_snapshot(
    checkpointer: BaseCheckpointSaver, thread_id: str, message: str
) -> dict[str, Any]:
    """The state of a thread's LATEST turn without running anything, for result
    recovery after a proxy timeout: the proxy cuts the response, but the server
    keeps running and checkpoints the finished turn — so the frontend polls this
    until the answer is ready.

    Returns status "done" (+ the shaped reply), "pending" (turn still running),
    or "unknown" (this process has no memory of the thread — cold start or a
    different instance; MemorySaver is per-process)."""
    checkpoint = checkpointer.get({"configurable": {"thread_id": thread_id}})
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
        return {"status": "done", **shape_result(turn)}
    return {"status": "pending"}


async def _auth_payload_from_grant(grant: dict[str, str]) -> dict[str, Any]:
    """Run one Bungie OAuth token grant and shape the auth payload the SPA keeps:
    tokens (with absolute expiry times, so the client needs no clock math beyond
    a comparison) plus the resolved Destiny membership."""
    async with httpx.AsyncClient() as client:
        r = await client.post(
            BUNGIE_TOKEN_URL,
            data={
                **grant,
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

    now = int(time.time())
    payload: dict[str, Any] = {
        "access_token": access_token,
        "membership_type": membership["membershipType"],
        "membership_id": membership["membershipId"],
        "display_name": membership.get("bungieGlobalDisplayName", "Guardian"),
        # 60s of skew so the client refreshes before Bungie actually rejects.
        "expires_at": now + int(token_data.get("expires_in", 3600)) - 60,
    }
    # Only confidential Bungie apps get refresh tokens; without one the client
    # simply falls back to a fresh login when the access token expires.
    if token_data.get("refresh_token"):
        payload["refresh_token"] = token_data["refresh_token"]
        payload["refresh_expires_at"] = now + int(
            token_data.get("refresh_expires_in", 7_776_000)
        )
    return payload


async def exchange_code(code: str) -> dict[str, Any]:
    """Exchange a Bungie OAuth auth code for tokens and resolve the Destiny
    membership — the server-side half of the web login (the client never sees
    the client id/secret)."""
    return await _auth_payload_from_grant(
        {"grant_type": "authorization_code", "code": code}
    )


async def refresh_tokens(refresh_token: str) -> dict[str, Any]:
    """Trade a Bungie refresh token for a fresh auth payload — lets a returning
    visitor skip the login redirect until the refresh token itself expires
    (~90 days) or is revoked. Raises on a rejected/expired refresh token."""
    return await _auth_payload_from_grant(
        {"grant_type": "refresh_token", "refresh_token": refresh_token}
    )
