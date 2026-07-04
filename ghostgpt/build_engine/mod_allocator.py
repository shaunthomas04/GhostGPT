"""Assign stat mods and tuning to a candidate armor set's combined base.

Each armor piece has one general mod socket that can hold a single stat mod, adding its
whole value (+10 major or +5 minor, energy permitting) to ONE of the six stats. Given a
set's combined base and the per-piece mod each piece can afford, this places those mods
to chase an ordered list of stat TARGETS: fill the first target's stat up to its goal,
then the second, and so on; anything left over goes on the top target's stat. The
arithmetic lives in `stat_calculator`; this is allocation policy only — no I/O, no LLM.

On top of the mods, each piece may have a TUNING socket (Tier 5 gear): a +5/-5 trade
toward one piece-specific stat, or the +1-to-all Balanced Tuning. `allocate_tuning`
picks the option per piece (greedily, in piece order) that most improves the scorer's
rank key, preferring "leave it empty" on ties so we never socket a plug that doesn't
help. Greedy is deterministic and near-exact here: options are small additive deltas
and the rank key caps progress at each goal, so per-piece local choices compose.

There are no hard failures — targets are goals, not constraints, so a set is always
allocated as close to the goals as its mods allow and then ranked by the scorer. The
greedy fill uses the smallest mod that reaches a target (least overshoot) so bigger mods
stay available for later targets.
"""

from typing import TYPE_CHECKING, Iterable

from ghostgpt.build_engine.stat_calculator import (
    ARTIFICE_BONUS,
    STAT_MAX,
    STAT_MIN,
    STAT_NAMES,
    TUNING_BALANCED,
    TUNING_TRADE,
    StatBlock,
)

if TYPE_CHECKING:
    from ghostgpt.build_engine.armor import ArmorPiece

# A single mod's placement: which stat it boosted and by how much.
ModPlacement = tuple[str, int]

# An ordered stat goal: reach `value` on `stat`, higher-priority goals first.
StatTarget = tuple[str, int]

# One piece's chosen tuning: (instance_id, plus_stat, minus_stat) for a +5/-5 trade,
# or (instance_id, None, None) for Balanced Tuning (+1 to all six).
TuningPlacement = tuple[str, str | None, str | None]

# One artifice piece's chosen +3 Forged mod: (instance_id, stat).
ArtificePlacement = tuple[str, str]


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


def _tuning_rank(values: dict[str, int], targets: tuple[StatTarget, ...]) -> tuple[int, ...]:
    """The scorer's rank key over a plain values dict, with clamping folded in — so
    greedy tuning judges options exactly the way finished builds are ranked."""
    clamped = {s: min(STAT_MAX, max(STAT_MIN, v)) for s, v in values.items()}
    return tuple(min(clamped[stat], goal) for stat, goal in targets) + (
        sum(clamped.values()),
    )


def _tuning_option_key(
    values: dict[str, int], targets: tuple[StatTarget, ...]
) -> tuple[int, ...]:
    """How good a tuning outcome is: TOTAL capped progress toward all targets first
    (so a +5 trade toward ANY requested stat beats Balanced's +1s — magnitude wins),
    then the scorer's priority-ordered rank as the tie-break (so a trade never robs a
    higher-priority target to feed a lower one, and totals settle the rest).

    This deliberately differs from the scorer's strict priority ordering: ranking
    builds lexicographically is right, but choosing a socket by it made "+1 to the top
    target" (Balanced) beat "+5 to the second target" (a trade) — technically ordered,
    humanly wrong (verified on a live run that Balanced-spammed a health+weapons ask)."""
    clamped = {s: min(STAT_MAX, max(STAT_MIN, v)) for s, v in values.items()}
    progress = sum(min(clamped[stat], goal) for stat, goal in targets)
    return (progress,) + _tuning_rank(values, targets)


def allocate_tuning(
    stats: StatBlock, pieces: Iterable["ArmorPiece"], targets: tuple[StatTarget, ...]
) -> tuple[StatBlock, list[TuningPlacement]]:
    """Choose each piece's tuning (one of its +5/-5 trades, Balanced, or nothing) on
    top of `stats`, chasing `targets`. Pieces are processed in order and each takes
    the option that strictly improves `_tuning_option_key` the most — ties keep the
    socket empty, so no-op plugs are never socketed.
    Returns the resulting (pre-clamp) StatBlock and the placements."""
    values = stats.as_dict()
    placements: list[TuningPlacement] = []

    for piece in pieces:
        if not piece.tuning_trades and not piece.tuning_balanced:
            continue
        best_key = _tuning_option_key(values, targets)
        best_delta: dict[str, int] | None = None
        best_placement: TuningPlacement | None = None

        options: list[tuple[dict[str, int], TuningPlacement]] = []
        if piece.tuning_balanced:
            options.append(
                ({s: TUNING_BALANCED for s in STAT_NAMES}, (piece.instance_id, None, None))
            )
        for plus, minus in piece.tuning_trades:
            options.append(
                ({plus: TUNING_TRADE, minus: -TUNING_TRADE}, (piece.instance_id, plus, minus))
            )

        for delta, placement in options:
            candidate = dict(values)
            for stat, d in delta.items():
                candidate[stat] += d
            key = _tuning_option_key(candidate, targets)
            if key > best_key:
                best_key, best_delta, best_placement = key, delta, placement

        if best_delta is not None and best_placement is not None:
            for stat, d in best_delta.items():
                values[stat] += d
            placements.append(best_placement)

    return StatBlock.of(**values), placements


def allocate_artifice(
    stats: StatBlock, pieces: Iterable["ArmorPiece"], targets: tuple[StatTarget, ...]
) -> tuple[StatBlock, list[ArtificePlacement]]:
    """Choose each artifice piece's +3 Forged mod on top of `stats`, chasing `targets`
    the same way the scorer ranks. Unlike tuning, +3 to *something* always helps (it's
    free total), so every artifice piece gets a placement; candidate stats are tried
    with the piece's CURRENTLY socketed Forged stat first, then targets in priority
    order, then the rest — so when several stats rank equally, the existing plug wins
    and no rewrite happens. Returns the (pre-clamp) StatBlock and the placements."""
    values = stats.as_dict()
    placements: list[ArtificePlacement] = []

    for piece in pieces:
        if not piece.is_artifice:
            continue
        # Candidate order doubles as the tie-break (first strict max wins).
        order = [s for s in (piece.artifice_current,) if s]
        order += [stat for stat, _ in targets if stat not in order]
        order += [s for s in STAT_NAMES if s not in order]

        best_stat = order[0]
        best_rank = None
        for stat in order:
            candidate = dict(values)
            candidate[stat] += ARTIFICE_BONUS
            rank = _tuning_rank(candidate, targets)
            if best_rank is None or rank > best_rank:
                best_rank, best_stat = rank, stat

        values[best_stat] += ARTIFICE_BONUS
        placements.append((piece.instance_id, best_stat))

    return StatBlock.of(**values), placements
