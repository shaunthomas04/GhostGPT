"""Tests for the agent's activity-lookup passthrough.

Network- and LLM-free: they drive the pure helper that decides this turn's final
answer — verbatim lookup JSON when an activity lookup ran, or the assistant's prose
otherwise. The key case is a chain (scout_players THEN a report): the report is the
answer, not the intermediate roster, and the chain must not be cut short.
"""

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from ghostgpt.agent import _lookup_final_answer, _lookup_tool_results_this_turn


def _ai_call(*names: str) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[{"name": n, "args": {}, "id": n} for n in names],
    )


def _tool(name: str, content: str) -> ToolMessage:
    return ToolMessage(content=content, name=name, tool_call_id=name)


def test_no_lookup_means_assistant_prose_is_the_answer() -> None:
    messages = [
        HumanMessage(content="where is my Fatebringer?"),
        _ai_call("search_item"),
        _tool("search_item", "Fatebringer — Vault"),
        AIMessage(content="It's in your vault, Guardian."),
    ]
    # Inventory tools are narrated by the LLM, not passed through.
    assert _lookup_final_answer(messages) is None


def test_single_lookup_is_surfaced_verbatim() -> None:
    payload = '{"kind": "scout", "summary": "Players from..."}'
    messages = [
        HumanMessage(content="who was in my last raid?"),
        _ai_call("scout_players"),
        _tool("scout_players", payload),
        AIMessage(content="(discarded narration)"),
    ]
    assert _lookup_final_answer(messages) == payload


def test_scout_then_report_chain_returns_the_report_not_the_roster() -> None:
    # The regression case: the model scouts to build the roster, THEN runs raid_report
    # for the named player. The answer is the report; the intermediate roster is dropped.
    roster = '{"kind": "scout", "summary": "roster"}'
    report = '{"kind": "raid_report", "bungie_name": "Roach", "summary": "report"}'
    messages = [
        HumanMessage(content="how good is roach at raids?"),
        _ai_call("scout_players"),
        _tool("scout_players", roster),
        _ai_call("raid_report"),
        _tool("raid_report", report),
        AIMessage(content="(discarded narration)"),
    ]
    assert _lookup_final_answer(messages) == report


def test_multiple_reports_are_wrapped_in_a_json_array() -> None:
    a = '{"kind": "raid_report", "bungie_name": "Roach"}'
    b = '{"kind": "raid_report", "bungie_name": "Tavian"}'
    messages = [
        HumanMessage(content="compare roach and tavian at raids"),
        _ai_call("raid_report"),
        _tool("raid_report", a),
        _ai_call("raid_report"),
        _tool("raid_report", b),
        AIMessage(content="(discarded narration)"),
    ]
    assert _lookup_final_answer(messages) == f"[{a},{b}]"


def test_only_the_current_turn_counts() -> None:
    # A lookup from a PRIOR turn must not leak into this turn's answer.
    old = '{"kind": "scout"}'
    messages = [
        HumanMessage(content="who was in my last raid?"),
        _ai_call("scout_players"),
        _tool("scout_players", old),
        AIMessage(content=old),
        HumanMessage(content="thanks!"),
        AIMessage(content="Anytime, Guardian."),
    ]
    assert _lookup_final_answer(messages) is None
    assert _lookup_tool_results_this_turn(messages) == []
