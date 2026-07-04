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
from ghostgpt.build_engine.mod_allocator import allocate, allocate_artifice, allocate_tuning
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
    tuning: tuple[tuple[str, str], ...] = (),
    balanced: bool = False,
    artifice: bool = False,
    artifice_current: str | None = None,
    set_hash: int = 0,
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
        set_hash=set_hash,
        tuning_trades=tuning,
        tuning_balanced=balanced,
        is_artifice=artifice,
        artifice_current=artifice_current,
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


# ── tuning allocation ─────────────────────────────────────────────────────────


def test_allocate_tuning_trades_toward_the_target() -> None:
    # 95 health, goal 100: the +health trade closes the gap — and of the two minus
    # options it takes from weapons, which sits at 0, so the -5 vanishes into the
    # clamp instead of costing 5 real melee points.
    p = piece("chest", "c", tuning=(("health", "melee"), ("health", "weapons")), health=0)
    stats, placements = allocate_tuning(
        StatBlock.of(health=95, melee=50), [p], (("health", 100),)
    )
    assert stats.get("health") == 100
    assert placements == [("c", "health", "weapons")]


def test_allocate_tuning_never_robs_a_higher_priority_target() -> None:
    # Melee (priority 1) is exactly met; the only trade would move 5 melee → health.
    # That drops the more important target, so the socket stays empty.
    p = piece("chest", "c", tuning=(("health", "melee"),))
    stats, placements = allocate_tuning(
        StatBlock.of(melee=100, health=95), [p], (("melee", 100), ("health", 100))
    )
    assert stats.get("melee") == 100
    assert placements == []


def test_allocate_tuning_prefers_a_trade_over_balanced_across_priorities() -> None:
    # The live regression: targets health (priority 1) then weapons; the piece can
    # only trade toward weapons. Balanced's +1 health must NOT beat the trade's +5
    # weapons — magnitude of progress wins, priority order only breaks ties.
    p = piece("helmet", "h", tuning=(("weapons", "grenade"),), balanced=True)
    stats, placements = allocate_tuning(
        StatBlock.of(health=129, weapons=79, grenade=30),
        [p],
        (("health", 150), ("weapons", 150)),
    )
    assert placements == [("h", "weapons", "grenade")]
    assert stats.get("weapons") == 84


def test_allocate_tuning_prefers_balanced_when_ranking_by_total() -> None:
    # No targets → builds rank by total. A trade is net-zero; Balanced adds +6.
    p = piece("chest", "c", tuning=(("health", "melee"),), balanced=True)
    stats, placements = allocate_tuning(StatBlock.of(health=50), [p], ())
    assert stats.total() == 56
    assert placements == [("c", None, None)]


def test_allocate_tuning_leaves_pieces_without_options_alone() -> None:
    stats, placements = allocate_tuning(
        StatBlock.of(health=95), [piece("chest", "c")], (("health", 100),)
    )
    assert stats.get("health") == 95
    assert placements == []


# ── artifice allocation ───────────────────────────────────────────────────────


def test_allocate_artifice_boosts_the_unmet_target() -> None:
    # Health (goal met) then super (unmet): the free +3 goes to super.
    p = piece("chest", "c", artifice=True)
    stats, placements = allocate_artifice(
        StatBlock.of(health=100, super=80), [p], (("health", 100), ("super", 100))
    )
    assert stats.get("super") == 83
    assert placements == [("c", "super")]


def test_allocate_artifice_keeps_the_current_forged_mod_on_ties() -> None:
    # All targets met → every stat's +3 ranks the same (+3 total). The piece already
    # has Melee Forged socketed, so that choice wins and no rewrite is needed.
    p = piece("chest", "c", artifice=True, artifice_current="melee")
    stats, placements = allocate_artifice(
        StatBlock.of(health=100), [p], (("health", 100),)
    )
    assert stats.get("melee") == 3
    assert placements == [("c", "melee")]


def test_allocate_artifice_ignores_non_artifice_pieces() -> None:
    stats, placements = allocate_artifice(
        StatBlock.of(health=95), [piece("chest", "c")], (("health", 100),)
    )
    assert stats.get("health") == 95
    assert placements == []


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


def test_optimize_never_swaps_copies_of_an_exotic_class_item() -> None:
    # Exotic class items roll random Spirit perk columns, so a better-statted copy is
    # NOT the same item — the equipped instance must stay, unlike other exotic slots.
    inv = [
        piece("class", "spirit_low", exotic=True, item_hash=555, health=5),
        piece("class", "spirit_high", exotic=True, item_hash=555, health=30),
        piece("helmet", "helmet"),
        piece("arms", "arms"),
        piece("chest", "chest"),
        piece("legs", "legs"),
    ]
    req = StatOptimizationRequest("titan", "spirit_low", targets=(("health", 200),))
    class_item = next(p for p in optimize(req, inv)[0].pieces if p.slot == "class")
    assert class_item.instance_id == "spirit_low"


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


def test_prune_keeps_a_statier_piece_from_dominating_a_tuning_capable_one() -> None:
    # `a` beats `b` on every stat, but `b` can tune +5 toward the targeted stat —
    # so neither dominates and both survive for the optimizer to weigh.
    a = piece("arms", "a", health=30)
    b = piece("arms", "b", health=28, tuning=(("health", "melee"),))
    assert prune_dominated([a, b], ("health",)) == [a, b]


def test_prune_keeps_an_artifice_piece_despite_lower_stats() -> None:
    # `a` beats `b` on stats, but `b`'s artifice socket is a free +3 anywhere.
    a = piece("arms", "a", health=30)
    b = piece("arms", "b", health=28, artifice=True)
    assert prune_dominated([a, b], ("health",)) == [a, b]


def test_optimize_uses_artifice_to_win_and_records_the_placement() -> None:
    # The plain chest has +2 more base health, but the artifice chest's free +3 nets
    # past it. Both host the same stat mods, so artifice is the only difference.
    inv = [
        piece("helmet", "exo", exotic=True, health=10),
        piece("arms", "arms"),
        piece("chest", "plain", health=20),
        piece("chest", "artifice", health=18, artifice=True),
        piece("legs", "legs"),
        piece("class", "class"),
    ]
    req = StatOptimizationRequest("titan", "exo", targets=(("health", 200),))
    best = optimize(req, inv)[0]
    chest = next(p for p in best.pieces if p.slot == "chest")
    assert chest.instance_id == "artifice"
    assert ("artifice", "health") in best.artifice_placements
    assert best.as_dict()["artifice"] == [{"instance_id": "artifice", "stat": "health"}]


def test_optimize_uses_tuning_to_win_and_records_the_placement() -> None:
    # The plain chest has more base health, but the Tier-5 chest's +health tuning
    # nets past it. Both host the same stat mods, so tuning is the only difference.
    inv = [
        piece("helmet", "exo", exotic=True, health=10),
        piece("arms", "arms"),
        piece("chest", "plain", health=20),
        piece("chest", "tuned", health=18, tuning=(("health", "weapons"),)),
        piece("legs", "legs"),
        piece("class", "class"),
    ]
    req = StatOptimizationRequest("titan", "exo", targets=(("health", 200),))
    best = optimize(req, inv)[0]
    chest = next(p for p in best.pieces if p.slot == "chest")
    assert chest.instance_id == "tuned"
    assert ("tuned", "health", "weapons") in best.tuning_placements
    assert best.as_dict()["tuning"] == [
        {"instance_id": "tuned", "plus": "health", "minus": "weapons"}
    ]


def test_optimize_rejects_a_non_exotic_or_missing_lock() -> None:
    inv = _one_per_slot_inventory()
    with pytest.raises(BuildEngineError):
        optimize(StatOptimizationRequest("titan", "arms"), inv)  # "arms" isn't exotic
    with pytest.raises(BuildEngineError):
        optimize(StatOptimizationRequest("titan", "nope"), inv)  # not in inventory


# ── armor sets (set-bonus system) ─────────────────────────────────────────────

SET_A, SET_B = 111, 222


def test_prune_keeps_a_requested_set_piece_despite_lower_stats() -> None:
    # `a` beats `b` on stats, but `b` belongs to the requested set — set count
    # outranks stats, so it must survive pruning.
    a = piece("arms", "a", health=30)
    b = piece("arms", "b", health=10, set_hash=SET_A)
    assert prune_dominated([a, b], ("health",), (SET_A,)) == [a, b]


def _set_inventory() -> list[ArmorPiece]:
    """Per non-exotic slot: one statier loose piece, one SET_A piece; arms and legs
    also have a SET_B piece."""
    inv = [piece("helmet", "exo", exotic=True, health=10)]
    for slot in ("arms", "chest", "legs", "class"):
        inv.append(piece(slot, f"{slot}_loose", health=25))
        inv.append(piece(slot, f"{slot}_a", health=15, set_hash=SET_A))
    inv.append(piece("arms", "arms_b", health=12, set_hash=SET_B))
    inv.append(piece("legs", "legs_b", health=12, set_hash=SET_B))
    return inv


def test_optimize_fills_four_slots_with_the_requested_set() -> None:
    # Set count outranks stats: the four SET_A pieces win their slots even though the
    # loose pieces roll 10 more health each.
    req = StatOptimizationRequest(
        "titan", "exo", targets=(("health", 200),), set_hashes=(SET_A,)
    )
    best = optimize(req, _set_inventory())[0]
    names = {p.instance_id for p in best.pieces}
    assert names == {"exo", "arms_a", "chest_a", "legs_a", "class_a"}
    assert best.set_counts == ((SET_A, 4),)


def test_optimize_degrades_gracefully_when_set_pieces_run_short() -> None:
    # Only two SET_A pieces owned: wear both, fill the rest with the best stats.
    inv = [p for p in _set_inventory() if p.instance_id not in ("chest_a", "class_a")]
    req = StatOptimizationRequest(
        "titan", "exo", targets=(("health", 200),), set_hashes=(SET_A,)
    )
    best = optimize(req, inv)[0]
    names = {p.instance_id for p in best.pieces}
    assert {"arms_a", "legs_a"} <= names
    assert {"chest_loose", "class_loose"} <= names
    assert best.set_counts == ((SET_A, 2),)


def test_optimize_two_sets_takes_two_of_each() -> None:
    # 2+2 (both 2-piece bonuses) must beat 4 of set A: min(4,2)+min(0,2)=2 < 2+2=4.
    req = StatOptimizationRequest(
        "titan", "exo", targets=(("health", 200),), set_hashes=(SET_A, SET_B)
    )
    best = optimize(req, _set_inventory())[0]
    counts = dict(best.set_counts)
    assert counts[SET_A] == 2 and counts[SET_B] == 2
    # The B pieces occupy arms+legs, so A holds chest+class.
    names = {p.instance_id for p in best.pieces}
    assert {"arms_b", "legs_b", "chest_a", "class_a"} <= names


def test_optimize_stats_break_ties_within_equal_set_counts() -> None:
    # Two copies of a SET_A chest with different rolls: same set score, so the
    # statier one wins.
    inv = _set_inventory() + [piece("chest", "chest_a2", health=20, set_hash=SET_A)]
    req = StatOptimizationRequest(
        "titan", "exo", targets=(("health", 200),), set_hashes=(SET_A,)
    )
    best = optimize(req, inv)[0]
    chest = next(p for p in best.pieces if p.slot == "chest")
    assert chest.instance_id == "chest_a2"


def test_request_rejects_too_many_or_duplicate_sets() -> None:
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("titan", "exo", set_hashes=(1, 2, 3))
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("titan", "exo", set_hashes=(1, 1))


def test_request_rejects_unknown_stat_class_and_negative_target() -> None:
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("titan", "exo", targets=(("stamina", 50),))
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("druid", "exo")
    with pytest.raises(BuildEngineError):
        StatOptimizationRequest("titan", "exo", targets=(("health", -5),))
