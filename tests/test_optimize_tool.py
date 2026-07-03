"""Tests for the optimize_stats tool's structured-target handling — the deterministic
LLM→engine bridge. The stat is a validated enum and the value an int, so the model's
tool-call can't smuggle in a bad stat or a non-numeric goal."""

from ghostgpt.tools import StatGoal, _goal_pairs


def test_goal_pairs_from_models_preserves_order() -> None:
    goals = [StatGoal(stat="health", value=100), StatGoal(stat="melee", value=100)]
    assert _goal_pairs(goals) == (("health", 100), ("melee", 100))


def test_goal_pairs_tolerates_dicts_clamps_and_drops_bad_stats() -> None:
    goals = [
        {"stat": "health", "value": 250},   # clamped to 200
        {"stat": "bogus", "value": 10},     # unknown stat → dropped
        {"stat": "Super", "value": 50},     # case-insensitive
    ]
    assert _goal_pairs(goals) == (("health", 200), ("super", 50))


def test_goal_pairs_handles_empty() -> None:
    assert _goal_pairs(None) == ()
    assert _goal_pairs([]) == ()
