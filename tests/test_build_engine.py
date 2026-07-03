"""Tests for the deterministic build engine (re-stat an existing build).

Pure and offline — no Bungie, no LLM, no manifest. They drive the optimizer and its
parts over hand-built ArmorPieces, exactly as CLAUDE.md intends ("usable from a REPL or
test without any LLM running"). The engine works from an ordered list of stat TARGETS:
reach each goal in priority order, and rank sets by how close they get.
"""

import pytest

from ghostgpt.build_engine.armor import ArmorPiece
from ghostgpt.build_engine.armor_search import candidates_by_slot, prune_dominated
from ghostgpt.build_engine.constraints import is_valid_set
from ghostgpt.build_engine.mod_allocator import allocate
from ghostgpt.build_engine.optimizer import (
    BuildEngineError,
    StatOptimizationRequest,
    optimize,
)
from ghostgpt.build_engine.scorer import rank_key
from ghostgpt.build_engine.stat_calculator import StatBlock


def piece(
    slot: str,
    name: str,
    *,
    exotic: bool = False,
    energy: int = 10,
    cls: str = "titan",
    item_hash: int = 0,
    **stats: int,
) -> ArmorPiece:
    return ArmorPiece(
        instance_id=name,
        name=name,
        slot=slot,
        class_name=cls,
        is_exotic=exotic,
        base=StatBlock.of(**stats),
        energy_capacity=energy,
        item_hash=item_hash,
    )


# ── mod_allocator ─────────────────────────────────────────────────────────────


def test_allocate_fills_targets_in_priority_order() -> None:
    # Reach health's goal first, then grenade's, with the mod pool.
    base = StatBlock.of(health=30, grenade=15, super=5, melee=5)
    stats, _ = allocate(base, [10, 10, 10, 10, 10], (("health", 50), ("grenade", 40)))
    assert stats.get("health") == 50   # 30 + 10 + 10
    assert stats.get("grenade") == 45  # 15 + 10 + 10 + 10 (least-overshoot from +10s)


def test_allocate_pours_leftover_into_the_top_target() -> None:
    base = StatBlock.of()
    stats, placements = allocate(base, [10, 10, 10], (("health", 10),))
    # One +10 reaches the goal; the other two pile onto health (the top target).
    assert stats.get("health") == 30
    assert placements == [("health", 10)] * 3


def test_allocate_gets_as_close_as_possible_when_unreachable() -> None:
    # Targets are goals, not constraints — never fails, just gets close.
    stats, _ = allocate(StatBlock.of(), [10, 10], (("health", 100),))
    assert stats.get("health") == 20


# ── scorer ────────────────────────────────────────────────────────────────────


def test_rank_key_prefers_the_next_target_over_exceeding_the_first() -> None:
    targets = (("health", 100), ("grenade", 50))
    hit_both = StatBlock.of(health=100, grenade=50)
    overshot_health = StatBlock.of(health=130, grenade=20)  # same total, wasted on health
    assert rank_key(hit_both, targets) > rank_key(overshot_health, targets)


def test_rank_key_with_no_targets_maximizes_total() -> None:
    more_total = StatBlock.of(health=40, grenade=40)  # total 80
    less_total = StatBlock.of(weapons=50)             # total 50
    assert rank_key(more_total, ()) > rank_key(less_total, ())


def test_rank_key_breaks_target_ties_by_total() -> None:
    # Both sets hit the health target equally → the higher TOTAL one wins.
    targets = (("health", 100),)
    richer = StatBlock.of(health=100, weapons=50)  # total 150
    leaner = StatBlock.of(health=100, weapons=20)  # total 120
    assert rank_key(richer, targets) > rank_key(leaner, targets)


# ── constraints & Pareto pruning ──────────────────────────────────────────────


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


def test_prune_drops_strictly_dominated_pieces() -> None:
    strong = piece("arms", "strong", health=20, grenade=20)
    weak = piece("arms", "weak", health=10, grenade=10)
    assert prune_dominated([strong, weak], ("health", "grenade")) == [strong]


def test_prune_keeps_pareto_tradeoffs() -> None:
    a = piece("arms", "a", health=20, grenade=5)
    b = piece("arms", "b", health=5, grenade=20)
    # A trade-off only when BOTH stats are relevant; on total alone they're equivalent.
    assert set(prune_dominated([a, b], ("health", "grenade"))) == {a, b}


def test_prune_is_tighter_when_only_one_stat_is_targeted() -> None:
    # Same two trade-off pieces, but the request only targets health → the higher-health
    # one dominates (both have the same total), so the frontier collapses.
    a = piece("arms", "a", health=20, grenade=5)
    b = piece("arms", "b", health=5, grenade=20)
    assert prune_dominated([a, b], ("health",)) == [a]


def test_candidates_pin_exotic_and_drop_wrong_class_and_extra_exotics() -> None:
    locked = piece("helmet", "exo", exotic=True, health=30)
    arms_ok = piece("arms", "arms_ok", grenade=10)
    arms_exotic = piece("arms", "arms_exo", exotic=True, grenade=30)
    hunter_arms = piece("arms", "hunter", cls="hunter", grenade=99)
    by_slot = candidates_by_slot([locked, arms_ok, arms_exotic, hunter_arms], "titan", locked)
    assert by_slot["helmet"] == [locked]
    assert by_slot["arms"] == [arms_ok]


# ── optimizer (end to end) ────────────────────────────────────────────────────


def _one_per_slot_inventory() -> list[ArmorPiece]:
    return [
        piece("helmet", "exo", exotic=True, health=20),
        piece("arms", "arms", grenade=15),
        piece("chest", "chest", health=10),
        piece("legs", "legs", super=5),
        piece("class", "class", melee=5),
    ]


def test_optimize_builds_around_the_locked_exotic_and_hits_targets() -> None:
    req = StatOptimizationRequest(
        class_name="titan",
        locked_exotic_instance_id="exo",
        targets=(("health", 50), ("grenade", 40)),
    )
    results = optimize(req, _one_per_slot_inventory())
    assert len(results) == 1
    best = results[0]
    assert {p.instance_id for p in best.pieces} == {"exo", "arms", "chest", "legs", "class"}
    assert best.stats.get("health") == 50
    assert best.stats.get("grenade") == 45
    assert best.pieces[0].is_exotic


def test_optimize_returns_empty_only_when_a_slot_has_no_armor() -> None:
    inv = [p for p in _one_per_slot_inventory() if p.slot != "class"]  # no class item
    req = StatOptimizationRequest("titan", "exo", targets=(("health", 50),))
    assert optimize(req, inv) == []


def test_optimize_ranks_the_set_that_gets_closer_to_the_target_first() -> None:
    inv = [
        piece("helmet", "exo", exotic=True, health=10),
        piece("arms", "arms"),
        piece("chest", "low", health=2),
        piece("chest", "high", health=30),
        piece("legs", "legs"),
        piece("class", "class"),
    ]
    req = StatOptimizationRequest("titan", "exo", targets=(("health", 200),))
    results = optimize(req, inv)
    assert results[0].pieces[2].instance_id == "high"


def test_optimize_handles_a_huge_inventory_without_erroring() -> None:
    # The regression: a big, diverse vault used to blow past the combination cap and
    # error. Now request-aware pruning + the top-K trim keep it tractable.
    import random

    rng = random.Random(0)
    inv = [piece("chest", "exo", exotic=True, super=20)]
    for slot in ("helmet", "arms", "legs", "class"):
        for i in range(60):
            inv.append(piece(
                slot, f"{slot}{i}",
                super=rng.randint(0, 30), health=rng.randint(0, 30),
                grenade=rng.randint(0, 30), melee=rng.randint(0, 30),
            ))
    req = StatOptimizationRequest("titan", "exo", targets=(("super", 200),))
    results = optimize(req, inv)  # must not raise
    assert results
    assert any(p.instance_id == "exo" for p in results[0].pieces)


def test_optimize_picks_the_best_rolled_copy_of_the_exotic() -> None:
    # Two copies of the same exotic (same item_hash); locked by the equipped (weaker) one,
    # but the engine considers all copies and should build with the better roll.
    inv = [
        piece("helmet", "exo_low", exotic=True, item_hash=999, health=5),
        piece("helmet", "exo_high", exotic=True, item_hash=999, health=30),
        piece("arms", "arms"),
        piece("chest", "chest"),
        piece("legs", "legs"),
        piece("class", "class"),
    ]
    req = StatOptimizationRequest("titan", "exo_low", targets=(("health", 200),))
    results = optimize(req, inv)
    helmet = next(p for p in results[0].pieces if p.slot == "helmet")
    assert helmet.instance_id == "exo_high"


def test_optimize_rejects_a_non_exotic_or_missing_lock() -> None:
    inv = _one_per_slot_inventory()
    with pytest.raises(BuildEngineError):
        optimize(StatOptimizationRequest("titan", "arms"), inv)  # "arms" isn't exotic
    with pytest.raises(BuildEngineError):
        optimize(StatOptimizationRequest("titan", "nope"), inv)  # not in inventory


def test_request_rejects_unknown_stat_class_and_negative_target() -> None:
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("titan", "exo", targets=(("stamina", 50),))
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("druid", "exo")
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("titan", "exo", targets=(("health", -5),))
