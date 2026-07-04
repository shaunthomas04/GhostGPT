"""Tests for the optimize_stats tool's structured-target handling — the deterministic
LLM→engine bridge. The stat is a validated enum and the value an int, so the model's
tool-call can't smuggle in a bad stat or a non-numeric goal — plus the report's
upgrade advice for locked artifice sockets."""

from ghostgpt.build_engine.armor import ArmorPiece
from ghostgpt.build_engine.optimizer import BuildResult
from ghostgpt.build_engine.stat_calculator import StatBlock
from ghostgpt.tools import (
    StatGoal,
    _format_equipped,
    _goal_pairs,
    _resolve_armor_sets,
    _set_summary,
)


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


OWNED_SETS = {"Techeun's Regalia": 111, "Last Discipline": 222, "Techsec": 333}


def test_resolve_armor_sets_matches_exact_substring_and_fuzzy() -> None:
    hashes, unmatched = _resolve_armor_sets(
        ["techeun's regalia", "last disc", "tecsec"], OWNED_SETS  # exact / substring / typo
    )
    assert hashes == (111, 222, 333)
    assert unmatched == []


def test_resolve_armor_sets_reports_unmatched_and_dedupes() -> None:
    hashes, unmatched = _resolve_armor_sets(
        ["techeun", "techeun's", "aeon garbage nonsense"], OWNED_SETS
    )
    assert hashes == (111,)  # both spellings collapse to one set
    assert unmatched == ["aeon garbage nonsense"]


def test_set_summary_states_bonus_tier_and_shortfall() -> None:
    build = BuildResult(
        pieces=(), stats=StatBlock.of(), mod_placements=(), set_counts=((111, 3),)
    )
    line = _set_summary(build, {111: "Techeun's Regalia"})
    assert "Techeun's Regalia ×3" in line
    assert "2-piece bonus active" in line
    assert "aimed for 4" in line

    full = BuildResult(
        pieces=(), stats=StatBlock.of(), mod_placements=(), set_counts=((111, 4),)
    )
    line = _set_summary(full, {111: "Techeun's Regalia"})
    assert "4-piece bonus active" in line and "aimed for" not in line


def test_set_summary_explains_the_bonus_perks() -> None:
    # The report tells the agent what each tier's perk does and whether it's active,
    # so it can explain the bonuses to the player.
    perks = {
        111: (
            (2, "Terminal Velocity", "Primary final blows boost reload."),
            (4, "Power Loader", "Orbs grant Special ammo progress."),
        )
    }
    build = BuildResult(
        pieces=(), stats=StatBlock.of(), mod_placements=(), set_counts=((111, 2),)
    )
    line = _set_summary(build, {111: "Last Discipline"}, perks)
    assert "2-piece [active] Terminal Velocity: Primary final blows boost reload." in line
    assert "4-piece [NOT active] Power Loader:" in line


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


def test_format_equipped_reports_already_in_place_plugs() -> None:
    # A resumed run where everything is already socketed must read as done, not
    # failed — the regression that made a re-run look like tuning never applied.
    build = BuildResult(
        pieces=(_piece("Vest", "chest"),), stats=StatBlock.of(), mod_placements=()
    )
    report = _format_equipped(
        "titan", "x", build, [], [], [], [],
        already=["Balanced Tuning → Vest", "+10 health on Vest"],
    )
    assert "Applied (0): nothing new." in report
    assert "Already in place (2): Balanced Tuning → Vest, +10 health on Vest." in report


def test_format_equipped_stays_quiet_without_locked_artifice() -> None:
    build = BuildResult(
        pieces=(_piece("Modern Arms", "arms"),),
        stats=StatBlock.of(),
        mod_placements=(),
    )
    report = _format_equipped("titan", "x", build, [], [], [], [])
    assert "artifice" not in report.casefold()
