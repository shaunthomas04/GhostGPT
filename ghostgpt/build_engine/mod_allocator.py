"""Assign stat mods and tuning to armor slots within energy limits.

Deterministic greedy allocation:
  1. Satisfy hard constraints (min_<stat>) in the order given.
  2. Bring each prioritized stat to 100 (baseline benefits cap).
  3. Push prioritized stats toward 200 (enhanced benefits).

Each armor piece holds at most one general stat mod (major +10 or minor +5),
limited by its remaining energy. Each Tier 5 piece additionally has a tuning
socket that moves 5 points from a donor stat into the tuned stat — the donor
is always a stat outside the request's priorities and constraints.
"""

from ghostgpt.build_engine.models import ArmorPiece, BuildRequest, ModAssignment
from ghostgpt.build_engine.stat_calculator import (
    BASELINE_THRESHOLD,
    MAJOR_MOD_BONUS,
    MINOR_MOD_BONUS,
    MOD_ENERGY_COSTS,
    STAT_CAP,
    STAT_NAMES,
    TUNING_BONUS,
    TUNING_GEAR_TIER,
)


class _Resources:
    def __init__(self, pieces: list[ArmorPiece]) -> None:
        # (remaining_energy, instance_id) for pieces that can still take a stat mod.
        # Sorted so the piece with the most energy is used first — deterministic.
        self.mod_slots: list[tuple[int, str]] = sorted(
            ((p.energy_capacity, p.instance_id) for p in pieces),
            key=lambda t: (-t[0], t[1]),
        )
        self.tuning_slots: list[str] = sorted(
            p.instance_id for p in pieces if p.gear_tier >= TUNING_GEAR_TIER
        )

    def take_mod(self, stat: str, kind: str) -> ModAssignment | None:
        major_cost, minor_cost = MOD_ENERGY_COSTS[stat]
        cost = major_cost if kind == "major" else minor_cost
        bonus = MAJOR_MOD_BONUS if kind == "major" else MINOR_MOD_BONUS
        for i, (energy, instance_id) in enumerate(self.mod_slots):
            if energy >= cost:
                self.mod_slots.pop(i)
                return ModAssignment(
                    stat=stat, bonus=bonus, kind=kind, piece_instance_id=instance_id
                )
        return None

    def take_tuning(self, stat: str, donor: str) -> ModAssignment | None:
        if not self.tuning_slots:
            return None
        instance_id = self.tuning_slots.pop(0)
        return ModAssignment(
            stat=stat,
            bonus=TUNING_BONUS,
            kind="tuning",
            piece_instance_id=instance_id,
            from_stat=donor,
        )


def _targets(request: BuildRequest) -> list[tuple[str, int]]:
    """Ordered (stat, target) pairs: hard constraints, then priorities to 100,
    then priorities to the 200 cap."""
    targets: list[tuple[str, int]] = []
    for key, value in request.constraints.items():
        if key.startswith("min_") and key[4:] in STAT_NAMES:
            targets.append((key[4:], min(int(value), STAT_CAP)))
    priorities = [s for s in request.stat_priorities if s in STAT_NAMES]
    targets.extend((stat, BASELINE_THRESHOLD) for stat in priorities)
    targets.extend((stat, STAT_CAP) for stat in priorities)
    return targets


def _protected_stats(request: BuildRequest) -> set[str]:
    """Stats that tuning must never drain points from."""
    protected = {s for s in request.stat_priorities if s in STAT_NAMES}
    for key in request.constraints:
        if key.startswith("min_") and key[4:] in STAT_NAMES:
            protected.add(key[4:])
    return protected


def allocate(
    pieces: list[ArmorPiece],
    base_stats: dict[str, int],
    request: BuildRequest,
) -> tuple[list[ModAssignment], dict[str, int]]:
    """Returns (mod assignments, final stats)."""
    final = {stat: base_stats.get(stat, 0) for stat in STAT_NAMES}
    resources = _Resources(pieces)
    protected = _protected_stats(request)
    mods: list[ModAssignment] = []

    def pick_donor(target_stat: str) -> str | None:
        eligible = [
            s
            for s in STAT_NAMES
            if s != target_stat and s not in protected and final[s] >= TUNING_BONUS
        ]
        if not eligible:
            return None
        # Drain the largest "spare" stat first; tie-break by canonical order.
        return max(eligible, key=lambda s: (final[s], -STAT_NAMES.index(s)))

    def take_tuning(stat: str) -> ModAssignment | None:
        donor = pick_donor(stat)
        if donor is None:
            return None
        return resources.take_tuning(stat, donor)

    def spend(stat: str, target: int) -> None:
        while final[stat] < target:
            deficit = target - final[stat]
            mod: ModAssignment | None
            if deficit >= MAJOR_MOD_BONUS:
                mod = resources.take_mod(stat, "major") or resources.take_mod(stat, "minor")
                mod = mod or take_tuning(stat)
            elif deficit >= MINOR_MOD_BONUS:
                mod = resources.take_mod(stat, "minor") or take_tuning(stat)
                mod = mod or resources.take_mod(stat, "major")
            else:
                mod = take_tuning(stat) or resources.take_mod(stat, "minor")
                mod = mod or resources.take_mod(stat, "major")
            if mod is None:
                return
            mods.append(mod)
            final[mod.stat] += mod.bonus
            if mod.from_stat:
                final[mod.from_stat] -= mod.bonus

    for stat, target in _targets(request):
        spend(stat, target)

    # Dump leftover mod slots into the highest-priority stat still under the cap.
    leftover_order = [s for s in request.stat_priorities if s in STAT_NAMES] or STAT_NAMES
    for stat in leftover_order:
        if final[stat] < STAT_CAP:
            spend(stat, STAT_CAP)

    return mods, final
