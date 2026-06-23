"""Assign stat mods to a candidate armor set's combined base.

Each armor piece has one general mod socket that can hold a single stat mod, adding
its whole value (+10 major or +5 minor, energy permitting) to ONE of the six stats.
Given a set's combined base and the per-piece mod each piece can afford, this decides
which stat each mod boosts: first cover every requested minimum, then pour what's left
into the priority order. The arithmetic lives in `stat_calculator`; this is allocation
policy only — no I/O, no LLM.

v1 is a deterministic greedy: it covers the largest remaining deficit with the
smallest mod that clears it (least overshoot), then dumps the remainder on the top
priority stat. That's optimal for the common "minimum tiers, then maximize one stat"
ask; a fuller search (DIM-style) can replace `allocate` without touching callers.
"""

from ghostgpt.build_engine.stat_calculator import STAT_MAX, STAT_NAMES, StatBlock

# A single mod's placement: which stat it boosted and by how much.
ModPlacement = tuple[str, int]


def allocate(
    base: StatBlock,
    mod_pool: list[int],
    minimums: dict[str, int],
    priorities: tuple[str, ...],
) -> tuple[StatBlock, list[ModPlacement]] | None:
    """Place each stat mod in `mod_pool` (its value) on one stat of `base`.

    Returns the resulting (pre-clamp) StatBlock and the placements, or None when the
    minimums can't be reached with this pool. Mods are whole-value (no splitting); a
    value of 0 means that piece can't afford any stat mod and is skipped."""
    mods = sorted((m for m in mod_pool if m > 0), reverse=True)
    values = base.as_dict()
    placements: list[ModPlacement] = []

    # 1) Cover minimums. Repeatedly take the stat that's furthest below its minimum
    # (ties broken toward higher priority) and clear it with the smallest mod that
    # covers the gap — least overshoot leaves the biggest mods for the priority stat.
    def deficits() -> dict[str, int]:
        return {s: minimums[s] - values[s] for s in minimums if values[s] < minimums[s]}

    gaps = deficits()
    while gaps and mods:
        stat = max(gaps, key=lambda s: (gaps[s], -_priority_rank(s, priorities)))
        covering = [m for m in mods if m >= gaps[stat]]
        pick = min(covering) if covering else mods[0]
        mods.remove(pick)
        values[stat] += pick
        placements.append((stat, pick))
        gaps = deficits()

    if deficits():
        return None  # not enough mod budget to satisfy every minimum

    # 2) Pour the rest into the priority order: top priority first, spilling to the
    # next once a stat hits the 200 cap.
    order = list(priorities) or list(STAT_NAMES)
    for mod in mods:
        target = next((s for s in order if values[s] < STAT_MAX), order[-1])
        values[target] += mod
        placements.append((target, mod))

    return StatBlock.of(**values), placements


def _priority_rank(stat: str, priorities: tuple[str, ...]) -> int:
    """0 for the top priority, larger further down; a big number when unprioritized."""
    return priorities.index(stat) if stat in priorities else len(STAT_NAMES) + 1
