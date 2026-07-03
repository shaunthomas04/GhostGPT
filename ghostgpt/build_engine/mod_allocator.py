"""Assign stat mods to a candidate armor set's combined base.

Each armor piece has one general mod socket that can hold a single stat mod, adding its
whole value (+10 major or +5 minor, energy permitting) to ONE of the six stats. Given a
set's combined base and the per-piece mod each piece can afford, this places those mods
to chase an ordered list of stat TARGETS: fill the first target's stat up to its goal,
then the second, and so on; anything left over goes on the top target's stat. The
arithmetic lives in `stat_calculator`; this is allocation policy only — no I/O, no LLM.

There are no hard failures — targets are goals, not constraints, so a set is always
allocated as close to the goals as its mods allow and then ranked by the scorer. The
greedy fill uses the smallest mod that reaches a target (least overshoot) so bigger mods
stay available for later targets.
"""

from ghostgpt.build_engine.stat_calculator import StatBlock

# A single mod's placement: which stat it boosted and by how much.
ModPlacement = tuple[str, int]

# An ordered stat goal: reach `value` on `stat`, higher-priority goals first.
StatTarget = tuple[str, int]


def allocate(
    base: StatBlock, mod_pool: list[int], targets: tuple[StatTarget, ...]
) -> tuple[StatBlock, list[ModPlacement]]:
    """Place each stat mod in `mod_pool` (its value) on one stat of `base`, chasing
    `targets` in order. Returns the resulting (pre-clamp) StatBlock and the placements.
    Mods are whole-value (no splitting); a 0 means that piece can't afford a mod."""
    mods = sorted((m for m in mod_pool if m > 0), reverse=True)
    values = base.as_dict()
    placements: list[ModPlacement] = []

    # Fill each target's stat up to its goal, in priority order. For each, spend the
    # smallest mod that reaches the goal (least overshoot); if none reaches, spend the
    # largest to get as close as possible, then keep going.
    for stat, target in targets:
        while values[stat] < target and mods:
            gap = target - values[stat]
            covering = [m for m in mods if m >= gap]
            pick = min(covering) if covering else mods[0]
            mods.remove(pick)
            values[stat] += pick
            placements.append((stat, pick))

    # Leftover mods (all targets already met) pile onto the top-priority stat as a bonus
    # — Armor 3.0 keeps rewarding stats past 100.
    if targets:
        bonus_stat = targets[0][0]
        for mod in mods:
            values[bonus_stat] += mod
            placements.append((bonus_stat, mod))

    return StatBlock.of(**values), placements
