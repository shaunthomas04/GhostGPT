"""Tests for the Armor 3.0 stat math (build_engine.stat_calculator).

Pure, network-free, LLM-free. The reconciliation tests assert the calculator
reproduces the exact stat numbers read off live armor by the probes that seeded the
module — so a sandbox change that breaks the model fails here loudly.
"""

import pytest

from ghostgpt.build_engine.stat_calculator import (
    STAT_HASHES,
    STAT_MAX,
    StatBlock,
    apply_balanced_tuning,
    apply_stat_mod,
    apply_tuning_trade,
    best_affordable_mod,
    has_tuning_trade,
    stat_mod_cost,
    stat_mod_value,
    strip_to_base,
)

# ── StatBlock ────────────────────────────────────────────────────────────────


def test_statblock_construction_and_access() -> None:
    b = StatBlock.of(weapons=30, super=25, health=20)
    assert b.get("weapons") == 30 and b.get("super") == 25 and b.get("health") == 20
    assert b.get("grenade") == 0  # unspecified → 0
    assert b.as_dict() == {
        "weapons": 30, "health": 20, "class": 0, "grenade": 0, "super": 25, "melee": 0
    }
    assert b.total() == 75


def test_statblock_rejects_unknown_stat() -> None:
    with pytest.raises(KeyError):
        StatBlock.of(weapns=10)  # typo must raise, not silently drop


def test_statblock_arithmetic_and_clamp() -> None:
    a = StatBlock.of(weapons=30, super=25)
    b = StatBlock.of(weapons=10, melee=5)
    assert (a + b).as_dict()["weapons"] == 40
    assert (a - b).as_dict()["weapons"] == 20
    # Clamp floors at 0 and caps at 200, applied across the whole block.
    assert StatBlock.of(weapons=250, super=-5).clamped().as_dict() == {
        "weapons": STAT_MAX, "health": 0, "class": 0, "grenade": 0, "super": 0, "melee": 0
    }


def test_statblock_from_hash_values_uses_real_hashes() -> None:
    by_hash = {STAT_HASHES["weapons"]: 30, STAT_HASHES["super"]: 35, 999999: 7}
    block = StatBlock.from_hash_values(by_hash)
    assert block.get("weapons") == 30 and block.get("super") == 35
    assert block.total() == 65  # the unknown hash 999999 is ignored


def test_priority_key_orders_for_lexicographic_max() -> None:
    order = ("weapons", "super", "melee")
    strong = StatBlock.of(weapons=100, super=80, melee=60)
    weak = StatBlock.of(weapons=100, super=70, melee=200)  # ties weapons, loses super
    # Sorting by the key descending puts the weapons→super→melee winner first.
    ranked = sorted([weak, strong], key=lambda b: b.priority_key(order), reverse=True)
    assert ranked[0] is strong


# ── Mods & tuning ────────────────────────────────────────────────────────────


def test_mod_values_and_costs() -> None:
    assert stat_mod_value(major=True) == 10 and stat_mod_cost(major=True) == 3
    assert stat_mod_value(major=False) == 5 and stat_mod_cost(major=False) == 1


def test_best_affordable_mod_by_leftover_energy() -> None:
    assert best_affordable_mod(0) is None
    assert best_affordable_mod(1) == (5, 1)    # only a minor fits
    assert best_affordable_mod(2) == (5, 1)    # still only a minor (major costs 3)
    assert best_affordable_mod(3) == (10, 3)   # a major now fits
    assert best_affordable_mod(7) == (10, 3)


def test_tuning_trade_moves_points() -> None:
    base = StatBlock.of(weapons=30, **{"class": 20})
    traded = apply_tuning_trade(base, plus_stat="weapons", minus_stat="class")
    assert traded.get("weapons") == 35 and traded.get("class") == 15
    # A no-op trade (same stat both ways) leaves the block unchanged.
    assert apply_tuning_trade(base, "weapons", "weapons") == base


def test_balanced_tuning_adds_one_to_all() -> None:
    out = apply_balanced_tuning(StatBlock.of(weapons=30, super=25))
    assert out.as_dict() == {
        "weapons": 31, "health": 1, "class": 1, "grenade": 1, "super": 26, "melee": 1
    }


def test_has_tuning_trade_by_gear_tier() -> None:
    assert has_tuning_trade(5) is True
    assert has_tuning_trade(4) is False
    assert has_tuning_trade(3) is False


# ── Reconciliation against live probe numbers ────────────────────────────────


def test_reconciles_tier5_arms_from_probe() -> None:
    # Real Arms (Tier 5): archetype rolled W30/Su25/H20, masterwork +5 to the three
    # unrolled stats, plus an equipped "Super Mod" (major +10). Live stats component
    # read W30 Su35 H20 Me5 Gr5 Cl5 — the calculator must reproduce exactly.
    base = StatBlock.of(weapons=30, super=25, health=20, melee=5, grenade=5, **{"class": 5})
    final = apply_stat_mod(base, "super", major=True).clamped()
    assert final.as_dict() == {
        "weapons": 30, "health": 20, "class": 5, "grenade": 5, "super": 35, "melee": 5
    }


def test_reconciles_tier4_helmet_from_probe() -> None:
    # Real Helmet (Tier 4): rolled W30/Su25/Me19, no masterwork bonus to unrolled (its
    # masterwork plug only added energy), plus a "Minor Super Mod" (+5). Live: W30 Su30 Me19.
    base = StatBlock.of(weapons=30, super=25, melee=19)
    final = apply_stat_mod(base, "super", major=False).clamped()
    assert final.as_dict() == {
        "weapons": 30, "health": 0, "class": 0, "grenade": 0, "super": 30, "melee": 19
    }


def test_strip_to_base_recovers_fixed_roll() -> None:
    # Inverse of the Arms case: peel the equipped Super major mod off the live stats to
    # get the fixed base the optimizer reuses (tuning socket was empty).
    live = StatBlock.of(weapons=30, super=35, health=20, melee=5, grenade=5, **{"class": 5})
    base = strip_to_base(live, equipped_mod=StatBlock.of(super=10), equipped_tuning=StatBlock())
    assert base.as_dict() == {
        "weapons": 30, "health": 20, "class": 5, "grenade": 5, "super": 25, "melee": 5
    }
