"""Build engine tests — run with no LLM, no API keys, no network.

This is the CLAUDE.md guarantee that the engine is a standalone module.
Stat model: Armor 3.0 (weapons/health/class/grenade/super/melee, 0-200).
"""

import itertools

from ghostgpt.build_engine import ArmorPiece, ArmorSlot, BuildRequest, optimize
from ghostgpt.build_engine.mod_allocator import allocate
from ghostgpt.build_engine.stat_calculator import (
    MOD_ENERGY_COSTS,
    STAT_CAP,
    STAT_NAMES,
    combined_base,
    projected_masterwork_gain,
)

_counter = itertools.count(1)


def roll(primary: str, secondary: str, tertiary: str, scale: float = 1.0) -> dict[str, int]:
    """An archetype-style stat roll: primary 30, secondary 25, tertiary 20 at scale 1."""
    stats = {s: 0 for s in STAT_NAMES}
    stats[primary] = int(30 * scale)
    stats[secondary] = int(25 * scale)
    stats[tertiary] = int(20 * scale)
    return stats


def make_piece(slot: ArmorSlot, **overrides: object) -> ArmorPiece:
    n = next(_counter)
    defaults: dict[str, object] = {
        "instance_id": f"item-{n}",
        "item_hash": 1000 + n,
        "name": f"Test {slot.value} {n}",
        "slot": slot,
        "class_type": "titan",
        "gear_tier": 3,
        "energy_capacity": 10,
        "stats": roll("health", "class", "grenade"),
    }
    defaults.update(overrides)
    return ArmorPiece(**defaults)  # type: ignore[arg-type]


def make_inventory(pieces_per_slot: int = 4) -> list[ArmorPiece]:
    tertiaries = ["grenade", "weapons", "super", "melee"]
    inventory: list[ArmorPiece] = []
    for slot in ArmorSlot:
        for i in range(pieces_per_slot):
            inventory.append(
                make_piece(
                    slot,
                    stats=roll("health", "class", tertiaries[i], scale=1.0 - 0.1 * i),
                    gear_tier=5 if i == 0 else 3,
                    energy_capacity=11 if i == 0 else 10,
                )
            )
    return inventory


def gm_request(**overrides: object) -> BuildRequest:
    defaults: dict[str, object] = {
        "activity_type": "grandmaster",
        "character_class": "titan",
        "stat_priorities": ["health", "grenade", "class"],
        "constraints": {"min_health": 100},
    }
    defaults.update(overrides)
    return BuildRequest(**defaults)  # type: ignore[arg-type]


def test_returns_ranked_builds() -> None:
    results = optimize(make_inventory(), gm_request())
    assert results
    scores = [r.score for r in results]
    assert scores == sorted(scores, reverse=True)
    for result in results:
        assert len(result.pieces) == 5
        assert len({p.slot for p in result.pieces}) == 5


def test_deterministic() -> None:
    inventory = make_inventory()
    request = gm_request()
    first = optimize(inventory, request)
    second = optimize(inventory, request)
    assert [r.model_dump() for r in first] == [r.model_dump() for r in second]


def test_min_stat_constraint_enforced() -> None:
    for result in optimize(make_inventory(), gm_request()):
        assert result.final_stats["health"] >= 100


def test_stat_cap_respected() -> None:
    for result in optimize(make_inventory(), gm_request()):
        for stat in STAT_NAMES:
            assert result.final_stats[stat] >= 0
        assert result.total_stats <= STAT_CAP * len(STAT_NAMES)


def test_unreachable_constraint_returns_empty() -> None:
    request = gm_request(constraints={"min_health": 200, "min_super": 200})
    low_stat_inventory = [
        make_piece(slot, stats={s: 2 for s in STAT_NAMES}, gear_tier=1)
        for slot in ArmorSlot
    ]
    assert optimize(low_stat_inventory, request) == []


def test_at_most_one_exotic() -> None:
    inventory = make_inventory()
    inventory.append(
        make_piece(
            ArmorSlot.HELMET,
            name="Helm of Saint-14",
            is_exotic=True,
            stats=roll("health", "class", "super"),
        )
    )
    inventory.append(
        make_piece(
            ArmorSlot.CHEST,
            name="Heart of Inmost Light",
            is_exotic=True,
            stats=roll("health", "class", "grenade"),
        )
    )
    for result in optimize(inventory, gm_request()):
        assert sum(1 for p in result.pieces if p.is_exotic) <= 1


def test_preferred_exotic_always_included() -> None:
    inventory = make_inventory()
    inventory.append(
        make_piece(ArmorSlot.CHEST, name="Heart of Inmost Light", is_exotic=True)
    )
    request = gm_request(preferred_exotic="Heart of Inmost Light", constraints={})
    results = optimize(inventory, request)
    assert results
    for result in results:
        assert any(p.name == "Heart of Inmost Light" for p in result.pieces)


def test_mod_allocation_respects_slots_and_energy() -> None:
    pieces = [
        make_piece(slot, energy_capacity=7 if i < 2 else 10)
        for i, slot in enumerate(ArmorSlot)
    ]
    base = combined_base(pieces)
    mods, final = allocate(pieces, base, gm_request())

    general_mods = [m for m in mods if m.kind in ("major", "minor")]
    by_piece: dict[str, list[str]] = {}
    for mod in general_mods:
        by_piece.setdefault(mod.piece_instance_id, []).append(mod.kind)
    energy = {p.instance_id: p.energy_capacity for p in pieces}
    for kinds in by_piece.values():
        assert len(kinds) == 1  # one general stat mod per piece
    for mod in general_mods:
        major_cost, minor_cost = MOD_ENERGY_COSTS[mod.stat]
        cost = major_cost if mod.kind == "major" else minor_cost
        assert cost <= energy[mod.piece_instance_id]


def test_tuning_only_on_tier5_and_preserves_totals() -> None:
    pieces = [
        make_piece(slot, gear_tier=5 if i < 2 else 3)
        for i, slot in enumerate(ArmorSlot)
    ]
    base = combined_base(pieces)
    mods, final = allocate(pieces, base, gm_request())

    tuning_mods = [m for m in mods if m.kind == "tuning"]
    tier5_ids = {p.instance_id for p in pieces if p.gear_tier >= 5}
    assert len(tuning_mods) <= len(tier5_ids)
    for mod in tuning_mods:
        assert mod.piece_instance_id in tier5_ids
        assert mod.from_stat is not None
        # Tuning never drains a prioritized/constrained stat.
        assert mod.from_stat not in ("health", "grenade", "class")

    # Tuning moves points; general mods add them. Check exact bookkeeping.
    added = sum(m.bonus for m in mods if m.kind != "tuning")
    assert sum(final.values()) == sum(base.values()) + added


def test_masterwork_projection() -> None:
    piece = make_piece(ArmorSlot.HELMET, stats=roll("health", "class", "grenade"))
    gain = projected_masterwork_gain(piece)
    assert gain == {"weapons": 5, "super": 5, "melee": 5}

    masterworked = make_piece(
        ArmorSlot.HELMET,
        stats={**roll("health", "class", "grenade"), "weapons": 5, "super": 5, "melee": 5},
        is_masterworked=True,
    )
    assert projected_masterwork_gain(masterworked) == {}
