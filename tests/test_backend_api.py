"""The shared agent-service glue (ghostgpt.agent_service) + the FastAPI surface
(backend/main.py). Offline: nothing here touches Bungie or the LLM — turns are
seeded into a real MemorySaver through a stub graph, and only the no-network
routes of the HTTP app are driven."""

import sys
from pathlib import Path
from typing import Annotated, Any

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langgraph.graph.message import add_messages
from pydantic import BaseModel, Field

from ghostgpt.agent_service import poll_snapshot, shape_result

# backend/ is an app directory, not an installed package — import it by path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# ── shape_result ──────────────────────────────────────────────────────────────


def test_shape_result_plain_turn() -> None:
    messages = [
        HumanMessage(content="hello"),
        AIMessage(content="Hello, Guardian."),
    ]
    out = shape_result(messages)
    assert out == {"reply": "Hello, Guardian.", "tool_calls": [], "lookups": []}


def test_shape_result_lookup_turn_carries_cards() -> None:
    # A lookup turn: assistant calls a report tool, the ToolMessage carries the
    # structured JSON, and the final narration is Ghost's take.
    messages = [
        HumanMessage(content="how good is my fireteam?"),
        AIMessage(content="", tool_calls=[
            {"name": "rank_players", "args": {}, "id": "c1"},
        ]),
        ToolMessage(
            content='{"ok": true, "kind": "player_ranking", "summary": "s", '
            '"activity_name": "VoG", "ranked_by": "raiding experience", "entries": []}',
            name="rank_players",
            tool_call_id="c1",
        ),
        AIMessage(content="Solstyce carries."),
    ]
    out = shape_result(messages)
    assert out["reply"] == "Solstyce carries."
    assert out["tool_calls"] == ["rank_players"]
    assert out["lookups"][0]["kind"] == "player_ranking"


def test_shape_result_empty_reply_only_placeholder_without_lookups() -> None:
    assert shape_result([HumanMessage(content="x"), AIMessage(content="")])["reply"] == "(no response)"


# ── poll_snapshot (turn recovery) ─────────────────────────────────────────────


class _State(BaseModel):
    messages: Annotated[list[Any], add_messages] = Field(default_factory=list)


def _seeded_checkpointer(reply: AIMessage, question: str) -> MemorySaver:
    """A MemorySaver holding one REAL checkpointed turn (question -> reply)."""

    async def assistant(_state: _State) -> dict[str, Any]:
        return {"messages": [reply]}

    saver = MemorySaver()
    graph = StateGraph(_State)
    graph.add_node("assistant", assistant)
    graph.set_entry_point("assistant")
    graph.add_edge("assistant", END)
    app = graph.compile(checkpointer=saver)
    import asyncio

    asyncio.run(app.ainvoke(
        {"messages": [HumanMessage(content=question)]},
        {"configurable": {"thread_id": "t1"}},
    ))
    return saver


def test_poll_snapshot_done_pending_unknown() -> None:
    saver = _seeded_checkpointer(AIMessage(content="42"), "meaning of life?")

    done = poll_snapshot(saver, "t1", "meaning of life?")
    assert done["status"] == "done" and done["reply"] == "42"

    # A different message than the checkpointed turn → still pending.
    assert poll_snapshot(saver, "t1", "something else")["status"] == "pending"
    # A thread this process never saw → unknown.
    assert poll_snapshot(saver, "nope", "meaning of life?")["status"] == "unknown"


def test_poll_snapshot_mid_turn_is_pending() -> None:
    # A turn that stopped after a tool REQUEST (no ToolMessage back yet) is
    # exactly what a checkpoint looks like mid-run.
    saver = _seeded_checkpointer(
        AIMessage(content="", tool_calls=[{"name": "raid_report", "args": {}, "id": "c1"}]),
        "how good is vault goblin?",
    )
    assert poll_snapshot(saver, "t1", "how good is vault goblin?")["status"] == "pending"


# ── FastAPI surface (no-network routes only) ──────────────────────────────────


@pytest.fixture()
def client() -> Any:
    from fastapi.testclient import TestClient

    from backend.main import app

    return TestClient(app)


def test_health(client: Any) -> None:
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "service": "ghostgpt-agent"}


def test_chat_missing_fields_is_friendly_400(client: Any) -> None:
    r = client.post("/api/chat", json={"message": "hi"})
    assert r.status_code == 400
    body = r.json()
    assert body["code"] == "bad_request"
    assert "access_token" in body["error"]


def test_chat_poll_unknown_thread(client: Any) -> None:
    r = client.post("/api/chat", json={"poll": True, "message": "m", "thread_id": "ghost"})
    assert r.status_code == 200
    assert r.json() == {"status": "unknown"}


def test_chat_poll_requires_fields(client: Any) -> None:
    r = client.post("/api/chat", json={"poll": True})
    assert r.status_code == 400
    assert r.json()["code"] == "bad_request"


def test_ask_refuses_non_localhost(client: Any) -> None:
    # TestClient's synthetic host isn't 127.0.0.1 — exactly the case /api/ask
    # must refuse, since it answers as the machine owner's account.
    r = client.get("/api/ask", params={"q": "hello"})
    assert r.status_code == 403
    assert "local-only" in r.text


def test_devsession_refuses_non_localhost(client: Any) -> None:
    # Hands out the machine owner's session — same guard as /api/ask.
    r = client.get("/api/devsession")
    assert r.status_code == 403


def test_ask_caller_allowed_rules() -> None:
    from backend.main import ask_caller_allowed

    # Loopback always allowed; private ranges only behind the Docker flag;
    # public addresses and non-addresses never.
    assert ask_caller_allowed("127.0.0.1", False)
    assert ask_caller_allowed("::1", False)
    assert not ask_caller_allowed("172.17.0.1", False)   # Docker bridge, flag off
    assert ask_caller_allowed("172.17.0.1", True)        # Docker bridge, flag on
    assert ask_caller_allowed("192.168.1.20", True)
    assert not ask_caller_allowed("8.8.8.8", True)       # public — never
    assert not ask_caller_allowed("testclient", True)    # not an address — never


def test_api_docs_served(client: Any) -> None:
    # Self-hosters get interactive API docs for building their own frontends.
    assert client.get("/api/docs").status_code == 200
    schema = client.get("/api/openapi.json").json()
    assert "/api/chat" in schema["paths"]


def test_chat_requires_api_key_when_configured(client: Any, monkeypatch: Any) -> None:
    from ghostgpt.config import settings

    monkeypatch.setattr(settings, "server_api_key", "sekrit")
    body = {"poll": True, "message": "m", "thread_id": "t"}

    # No key / wrong key → 401 with the shared envelope; right key → served.
    assert client.post("/api/chat", json=body).status_code == 401
    assert client.post("/api/chat", json=body).json()["code"] == "bad_api_key"
    wrong = client.post("/api/chat", json=body, headers={"X-GhostGPT-Key": "nope"})
    assert wrong.status_code == 401
    ok = client.post("/api/chat", json=body, headers={"X-GhostGPT-Key": "sekrit"})
    assert ok.status_code == 200 and ok.json() == {"status": "unknown"}


def test_session_cache_roundtrip_ttl_and_cap() -> None:
    from ghostgpt.agent_service import (
        SESSION_CAP,
        SESSION_STATE_ATTRS,
        SESSION_TTL_SECONDS,
        _session_states,
        restore_session,
        save_session,
    )
    from ghostgpt.inventory import SessionContext
    from ghostgpt.scouting import ScoutedActivity

    def ctx() -> SessionContext:
        return SessionContext(service=None, manifest=None, membership_type=3, membership_id="self")  # type: ignore[arg-type]

    _session_states.clear()
    roster = ScoutedActivity(
        activity_id="a1", mode_label="Raid", activity_name="VoG", period="", modes=(4,)
    )

    # Round-trip: a fresh context gets the previous turn's scouting state back.
    first = ctx()
    first.last_scout = roster
    first.raid_reports["p1"] = "cached-report"  # type: ignore[assignment]
    save_session(first, "t1", now=1000.0)
    second = ctx()
    restore_session(second, "t1", now=1001.0)
    assert second.last_scout is roster
    assert second.raid_reports == {"p1": "cached-report"}

    # TTL: an expired thread starts fresh (and is dropped from the store).
    third = ctx()
    restore_session(third, "t1", now=1000.0 + SESSION_TTL_SECONDS + 1)
    assert third.last_scout is None and "t1" not in _session_states

    # Cap: oldest thread is evicted once over the limit.
    for i in range(SESSION_CAP + 5):
        save_session(ctx(), f"cap-{i}", now=2000.0)
    assert len(_session_states) == SESSION_CAP and "cap-0" not in _session_states

    # Every cached attr actually exists on SessionContext (guards against drift).
    probe = ctx()
    for attr in SESSION_STATE_ATTRS:
        assert hasattr(probe, attr)
    _session_states.clear()


def test_auth_login_redirects_to_bungie_with_state_cookie(client: Any) -> None:
    r = client.get("/auth/login", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("https://www.bungie.net/en/OAuth/Authorize")
    assert "ghostgpt_oauth_state" in r.headers.get("set-cookie", "")


def test_auth_callback_rejects_bad_state(client: Any) -> None:
    r = client.get("/auth/callback?code=abc&state=notmine")
    assert r.status_code == 400


def test_auth_callback_hands_off_to_frontend_origin(client: Any, monkeypatch: Any) -> None:
    # Separately-hosted frontend: after the (stubbed) code exchange, the callback
    # must redirect to FRONTEND_ORIGIN with the payload in the URL FRAGMENT.
    import backend.main as backend_main
    from ghostgpt.config import settings

    async def fake_exchange(code: str) -> dict[str, Any]:
        return {"access_token": "tok", "membership_type": 3,
                "membership_id": "m1", "display_name": "Guardian"}

    monkeypatch.setattr(backend_main, "exchange_code", fake_exchange)
    monkeypatch.setattr(settings, "frontend_origin", "https://my-ghost.app/")

    client.cookies.set("ghostgpt_oauth_state", "st4te")
    r = client.get("/auth/callback?code=abc&state=st4te", follow_redirects=False)

    assert r.status_code == 302
    location = r.headers["location"]
    assert location.startswith("https://my-ghost.app/#ghostgpt_auth=")
    assert "tok" in location and "m1" in location
    # The fragment carries the payload; nothing auth-shaped may be in the query.
    assert "?" not in location
