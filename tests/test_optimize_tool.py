"""Tests for the optimize_stats tool's structured-target handling — the deterministic
LLM→engine bridge. The stat is a validated enum and the value an int, so the model's
tool-call can't smuggle in a bad stat or a non-numeric goal — plus the report's
upgrade advice for locked artifice sockets."""

from ghostgpt.build_engine.armor import ArmorPiece
from ghostgpt.build_engine.optimizer import BuildResult
from ghostgpt.build_engine.stat_calculator import StatBlock
from ghostgpt.tools import StatGoal, _format_equipped, _goal_pairs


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


def _piece(name: str, slot: str, *, artifice_locked: bool = False) -> ArmorPiece:
    return ArmorPiece(
        instance_id=name, name=name, slot=slot, class_name="titan", is_exotic=False,
        base=StatBlock.of(), artifice_locked=artifice_locked,
    )


def test_format_equipped_suggests_upgrading_locked_artifice_pieces() -> None:
    build = BuildResult(
        pieces=(
            _piece("Old Exotic Helm", "helmet", artifice_locked=True),
            _piece("Modern Arms", "arms"),
        ),
        stats=StatBlock.of(health=100),
        mod_placements=(),
    )
    report = _format_equipped("titan", "Old Exotic Helm", build, ["Old Exotic Helm"], [], [], [])
    assert "Old Exotic Helm still has a locked artifice socket" in report
    assert "Modern Arms" not in report.split("Tip:")[1]


def test_format_equipped_stays_quiet_without_locked_artifice() -> None:
    build = BuildResult(
        pieces=(_piece("Modern Arms", "arms"),),
        stats=StatBlock.of(),
        mod_placements=(),
    )
    report = _format_equipped("titan", "x", build, [], [], [], [])
    assert "artifice" not in report.casefold()
