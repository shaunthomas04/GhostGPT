"""Tests for the agent's activity-lookup channel.

Network- and LLM-free: they drive the pure helper that decides which structured
payload(s) ride out alongside Ghost's prose for the UI to render as cards. The key
case is a chain (scout_players THEN a report): the report is the answer, not the
intermediate roster, and the chain must not be cut short.
"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ghostgpt.agent import (
    _lookup_tool_results_this_turn,
    _prune_incomplete_tool_calls,
    lookup_payloads,
)


def _ai_call(*names: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": n, "args": {}, "id": n} for n in names],
    )


def _tool(name: str, content: str) -> ToolMessage:
    return ToolMessage(content=content, name=name, tool_call_id=name)


def test_no_lookup_means_no_payloads() -> None:
    messages = [
        HumanMessage(content="where is my Fatebringer?"),
        _ai_call("search_item"),
        _tool("search_item", "Fatebringer — Vault"),
        AIMessage(content="It's in your vault, Guardian."),
    ]
    # Inventory tools are narrated by the LLM, not surfaced as cards.
    assert lookup_payloads(messages) == []


def test_single_lookup_is_parsed_into_a_dict() -> None:
    payload = '{"kind": "scout", "summary": "Players from..."}'
    messages = [
        HumanMessage(content="who was in my last raid?"),
        _ai_call("scout_players"),
        _tool("scout_players", payload),
        AIMessage(content="Here's your last fireteam, Guardian."),
    ]
    assert lookup_payloads(messages) == [{"kind": "scout", "summary": "Players from..."}]


def test_scout_then_report_chain_returns_the_report_not_the_roster() -> None:
    # The regression case: the model scouts to build the roster, THEN runs raid_report
    # for the named player. The card is the report; the intermediate roster is dropped.
    roster = '{"kind": "scout", "summary": "roster"}'
    report = '{"kind": "raid_report", "bungie_name": "Roach", "summary": "report"}'
    messages = [
        HumanMessage(content="how good is roach at raids?"),
        _ai_call("scout_players"),
        _tool("scout_players", roster),
        _ai_call("raid_report"),
        _tool("raid_report", report),
        AIMessage(content="Roach lives in raids, Guardian."),
    ]
    assert lookup_payloads(messages) == [
        {"kind": "raid_report", "bungie_name": "Roach", "summary": "report"}
    ]


def test_multiple_reports_are_each_returned() -> None:
    a = '{"kind": "raid_report", "bungie_name": "Roach"}'
    b = '{"kind": "raid_report", "bungie_name": "Tavian"}'
    messages = [
        HumanMessage(content="compare roach and tavian at raids"),
        _ai_call("raid_report"),
        _tool("raid_report", a),
        _ai_call("raid_report"),
        _tool("raid_report", b),
        AIMessage(content="Roach edges it, but it's close."),
    ]
    assert lookup_payloads(messages) == [
        {"kind": "raid_report", "bungie_name": "Roach"},
        {"kind": "raid_report", "bungie_name": "Tavian"},
    ]


def test_only_the_current_turn_counts() -> None:
    # A lookup from a PRIOR turn must not leak into this turn's payloads.
    old = '{"kind": "scout"}'
    messages = [
        HumanMessage(content="who was in my last raid?"),
        _ai_call("scout_players"),
        _tool("scout_players", old),
        AIMessage(content="Here you go."),
        HumanMessage(content="thanks!"),
        AIMessage(content="Anytime, Guardian."),
    ]
    assert lookup_payloads(messages) == []
    assert _lookup_tool_results_this_turn(messages) == []


# ── History sanitation (poisoned-thread recovery) ─────────────────────────────


def test_prune_drops_unanswered_tool_call_poisoning_a_thread() -> None:
    # A turn crashed after the assistant requested a tool but before the response,
    # then a new user turn arrived. The dangling request must be dropped so OpenAI
    # doesn't reject the whole history.
    messages = [
        HumanMessage(content="how good is duskfall at raiding?"),
        _ai_call("raid_report"),  # no ToolMessage followed — crash mid-turn
        HumanMessage(content="how good is duskfall at raiding?"),
    ]
    pruned = _prune_incomplete_tool_calls(messages)
    assert pruned == [messages[0], messages[2]]
    assert not any(getattr(m, "tool_calls", None) for m in pruned)


def test_prune_keeps_complete_exchanges_untouched() -> None:
    messages = [
        HumanMessage(content="who was in my last raid?"),
        _ai_call("scout_players"),
        _tool("scout_players", '{"kind": "scout"}'),
        AIMessage(content="Here's your fireteam."),
    ]
    assert _prune_incomplete_tool_calls(messages) == messages


def test_prune_drops_orphan_tool_response() -> None:
    # A ToolMessage whose assistant request got dropped is itself dropped.
    orphan = _tool("raid_report", '{"kind": "raid_report"}')
    messages = [HumanMessage(content="hi"), orphan, AIMessage(content="Hey.")]
    assert _prune_incomplete_tool_calls(messages) == [messages[0], messages[2]]


def test_prune_drops_partially_answered_parallel_calls() -> None:
    # Assistant asked for two tools but only one came back: drop the whole exchange.
    ai = _ai_call("scout_players", "raid_report")
    messages = [
        HumanMessage(content="scout and report"),
        ai,
        _tool("scout_players", '{"kind": "scout"}'),  # raid_report never responded
        HumanMessage(content="still there?"),
    ]
    pruned = _prune_incomplete_tool_calls(messages)
    assert pruned == [messages[0], messages[3]]
