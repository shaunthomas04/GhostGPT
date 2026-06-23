"""Tests for the deterministic build engine (re-stat an existing build).

Pure and offline — no Bungie, no LLM, no manifest. They drive the optimizer and its
parts over hand-built ArmorPieces, exactly as CLAUDE.md intends ("usable from a REPL or
test without any LLM running").
"""

import pytest

from ghostgpt.build_engine.armor import ArmorPiece
from ghostgpt.build_engine.armor_search import candidates_by_slot, prune_dominated
from ghostgpt.build_engine.constraints import is_valid_set, meets_minimums
from ghostgpt.build_engine.mod_allocator import allocate
from ghostgpt.build_engine.optimizer import (
    BuildEngineError,
    StatOptimizationRequest,
    optimize,
)
from ghostgpt.build_engine.scorer import rank_key
from ghostgpt.build_engine.stat_calculator import StatBlock


def piece(
    slot: str, name: str, *, exotic: bool = False, energy: int = 10, cls: str = "titan", **stats: int
) -> ArmorPiece:
    return ArmorPiece(
        instance_id=name,
        name=name,
        slot=slot,
        class_name=cls,
        is_exotic=exotic,
        base=StatBlock.of(**stats),
        energy_capacity=energy,
    )


# ── mod_allocator ─────────────────────────────────────────────────────────────


def test_allocate_pours_leftover_mods_into_top_priority() -> None:
    # base health=30; one minimum (health>=50) and five +10 mods. Two mods clear the
    # floor, the other three pile onto the top priority (health), since it never caps.
    base = StatBlock.of(health=30, grenade=15, super=5, melee=5)
    out = allocate(base, [10, 10, 10, 10, 10], {"health": 50}, ("health", "grenade"))
    assert out is not None
    stats, placements = out
    assert stats.as_dict() == {
        "weapons": 0, "health": 80, "class": 0, "grenade": 15, "super": 5, "melee": 5
    }
    assert placements == [("health", 10)] * 5


def test_allocate_covers_a_minimum_with_least_overshoot() -> None:
    # grenade needs +5; with both a +10 and a +5 available, the +5 is used so the +10
    # is free for the priority stat.
    base = StatBlock.of(grenade=45)
    out = allocate(base, [10, 5], {"grenade": 50}, ("super",))
    assert out is not None
    stats, placements = out
    assert ("grenade", 5) in placements
    assert ("super", 10) in placements
    assert stats.get("grenade") == 50 and stats.get("super") == 10


def test_allocate_returns_none_when_minimums_unreachable() -> None:
    # Two +10 mods can add at most 20; a 100-point deficit can't be met.
    assert allocate(StatBlock.of(health=0), [10, 10], {"health": 100}, ()) is None


# ── scorer & constraints ──────────────────────────────────────────────────────


def test_rank_key_orders_by_priority_then_total() -> None:
    a = StatBlock.of(health=90, grenade=40)
    b = StatBlock.of(health=80, grenade=100)
    # Health is the top priority, so a (more health) outranks b despite b's higher total.
    assert rank_key(a, ("health", "grenade")) > rank_key(b, ("health", "grenade"))


def test_is_valid_set_requires_one_per_slot_and_at_most_one_exotic() -> None:
    full = [
        piece("helmet", "h", exotic=True),
        piece("arms", "a"),
        piece("chest", "c"),
        piece("legs", "l"),
        piece("class", "cl"),
    ]
    assert is_valid_set(full)
    assert not is_valid_set(full[:4])  # missing a slot
    two_exotics = full[:]
    two_exotics[1] = piece("arms", "a2", exotic=True)
    assert not is_valid_set(two_exotics)


def test_meets_minimums() -> None:
    stats = StatBlock.of(health=100, grenade=40)
    assert meets_minimums(stats, {"health": 100, "grenade": 40})
    assert not meets_minimums(stats, {"health": 101})


# ── armor_search (Pareto pruning) ─────────────────────────────────────────────


def test_prune_drops_strictly_dominated_pieces() -> None:
    strong = piece("arms", "strong", health=20, grenade=20)
    weak = piece("arms", "weak", health=10, grenade=10)  # strong beats it on both
    assert prune_dominated([strong, weak]) == [strong]


def test_prune_keeps_pareto_tradeoffs() -> None:
    a = piece("arms", "a", health=20, grenade=5)
    b = piece("arms", "b", health=5, grenade=20)  # neither dominates the other
    kept = prune_dominated([a, b])
    assert set(kept) == {a, b}


def test_candidates_pin_exotic_and_drop_wrong_class_and_extra_exotics() -> None:
    locked = piece("helmet", "exo", exotic=True, health=30)
    arms_ok = piece("arms", "arms_ok", grenade=10)
    arms_exotic = piece("arms", "arms_exo", exotic=True, grenade=30)  # 2nd exotic — excluded
    hunter_arms = piece("arms", "hunter", cls="hunter", grenade=99)  # wrong class — excluded
    by_slot = candidates_by_slot([locked, arms_ok, arms_exotic, hunter_arms], "titan", locked)
    assert by_slot["helmet"] == [locked]
    assert by_slot["arms"] == [arms_ok]


# ── optimizer (end to end) ────────────────────────────────────────────────────


def _one_per_slot_inventory() -> list[ArmorPiece]:
    # A single candidate in every non-exotic slot → exactly one valid set, so the
    # expected stats are hand-computable.
    return [
        piece("helmet", "exo", exotic=True, health=20),
        piece("arms", "arms", grenade=15),
        piece("chest", "chest", health=10),
        piece("legs", "legs", super=5),
        piece("class", "class", melee=5),
    ]


def test_optimize_builds_around_the_locked_exotic_and_meets_the_minimum() -> None:
    inv = _one_per_slot_inventory()
    req = StatOptimizationRequest(
        class_name="titan",
        locked_exotic_instance_id="exo",
        minimums={"health": 50},
        priorities=("health", "grenade"),
    )
    results = optimize(req, inv)
    assert len(results) == 1
    best = results[0]
    assert {p.instance_id for p in best.pieces} == {"exo", "arms", "chest", "legs", "class"}
    # base health 30, +20 to clear the floor, +30 leftover all onto health.
    assert best.stats.get("health") == 80
    assert best.stats.get("health") >= 50
    assert best.pieces[0].is_exotic  # the exotic is in the set


def test_optimize_returns_empty_when_no_set_meets_minimums() -> None:
    req = StatOptimizationRequest(
        class_name="titan",
        locked_exotic_instance_id="exo",
        minimums={"health": 300},  # unreachable
    )
    assert optimize(req, _one_per_slot_inventory()) == []


def test_optimize_ranks_better_distribution_first() -> None:
    # Two chest options; the high-health one should win for a health-priority request.
    inv = [
        piece("helmet", "exo", exotic=True, health=10),
        piece("arms", "arms"),
        piece("chest", "low", health=2),
        piece("chest", "high", health=30),
        piece("legs", "legs"),
        piece("class", "class"),
    ]
    req = StatOptimizationRequest(
        class_name="titan", locked_exotic_instance_id="exo", priorities=("health",)
    )
    results = optimize(req, inv)
    assert results[0].pieces[2].instance_id == "high"


def test_optimize_rejects_a_non_exotic_or_missing_lock() -> None:
    inv = _one_per_slot_inventory()
    with pytest.raises(BuildEngineError):
        optimize(StatOptimizationRequest("titan", "arms"), inv)  # "arms" isn't exotic
    with pytest.raises(BuildEngineError):
        optimize(StatOptimizationRequest("titan", "nope"), inv)  # not in inventory


def test_request_rejects_unknown_stat_and_class() -> None:
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("titan", "exo", minimums={"stamina": 50})
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("druid", "exo")
