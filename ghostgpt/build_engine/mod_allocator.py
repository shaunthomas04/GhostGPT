"""Assign stat mods and tuning to a candidate armor set's combined base.

Each armor piece has one general mod socket that can hold a single stat mod, adding its
whole value (+10 major or +5 minor, energy permitting) to ONE of the six stats. Given a
set's combined base and the per-piece mod each piece can afford, this places those mods
to chase an ordered list of stat TARGETS: fill the first target's stat up to its goal,
then the second, and so on; anything left over goes on the top target's stat. The
arithmetic lives in `stat_calculator`; this is allocation policy only — no I/O, no LLM.

On top of the mods, each piece may have a TUNING socket (Tier 5 gear): a +5/-5 trade
toward one piece-specific stat, or the +1-to-all Balanced Tuning. `allocate_tuning`
picks every tuning-capable piece's option JOINTLY via an exact brute-force search
(a build has only 5 armor pieces, each with a handful of options, so this is cheap —
see `_allocate_tuning_exact`), falling back to a piece-by-piece greedy approximation
only if that search space is ever unexpectedly large.

There are no hard failures — targets are goals, not constraints, so a set is always
allocated as close to the goals as its mods allow and then ranked by the scorer. The
greedy fill uses the smallest mod that reaches a target (least overshoot) so bigger mods
stay available for later targets.
"""

from itertools import product
from typing import TYPE_CHECKING, Iterable

from ghostgpt.build_engine.stat_calculator import (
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


# Cap on the joint tuning search space (product of every tuning-capable piece's option
# count) below which we brute-force the EXACT best combination rather than fall back to
# the greedy heuristic. A build has at most 5 armor pieces, each with at most 7 options
# (Balanced + up to 5 trade variants + "leave it empty"), so the true worst case (5
# fully-flexible pieces at once) is 7**5 = 16,807 — comfortably under this cap. The cap
# exists only to protect against some future/unusual case with far more per-piece
# options than the game currently has; it should essentially never trigger in practice.
_MAX_TUNING_SEARCH_SPACE = 20_000


def _piece_tuning_options(
    piece: "ArmorPiece",
) -> list[tuple[dict[str, int], TuningPlacement | None]]:
    """Every option this piece's tuning socket offers, as (stat deltas, placement):
    "leave it empty" (no delta, None placement) is always first so it's preferred on
    ties, then Balanced, then each +5/-5 trade."""
    options: list[tuple[dict[str, int], TuningPlacement | None]] = [({}, None)]
    if piece.tuning_balanced:
        options.append(
            ({s: TUNING_BALANCED for s in STAT_NAMES}, (piece.instance_id, None, None))
        )
    for plus, minus in piece.tuning_trades:
        options.append(
            ({plus: TUNING_TRADE, minus: -TUNING_TRADE}, (piece.instance_id, plus, minus))
        )
    return options


def _apply_deltas(values: dict[str, int], delta: dict[str, int]) -> dict[str, int]:
    out = dict(values)
    for stat, d in delta.items():
        out[stat] += d
    return out


def _allocate_tuning_exact(
    values: dict[str, int],
    tunable: list["ArmorPiece"],
    targets: tuple[StatTarget, ...],
) -> tuple[dict[str, int], list[TuningPlacement]]:
    """The TRUE best joint assignment of every tunable piece's option, found by
    brute-forcing the full cross product. A piece's best individual choice can depend
    on what another tuning-capable piece in the same build does (e.g. a trade is only
    worth its minus-side cost if nothing else already covers that target another way),
    so only a joint search is guaranteed optimal — see module docstring."""
    per_piece_options = [_piece_tuning_options(p) for p in tunable]
    best_values = values
    best_placements: list[TuningPlacement] = []
    best_key = _tuning_option_key(values, targets)
    for combo in product(*per_piece_options):
        candidate = dict(values)
        placements: list[TuningPlacement] = []
        for delta, placement in combo:
            for stat, d in delta.items():
                candidate[stat] += d
            if placement is not None:
                placements.append(placement)
        key = _tuning_option_key(candidate, targets)
        if key > best_key:
            best_key, best_values, best_placements = key, candidate, placements
    return best_values, best_placements


def _allocate_tuning_greedy(
    values: dict[str, int],
    tunable: list["ArmorPiece"],
    targets: tuple[StatTarget, ...],
) -> tuple[dict[str, int], list[TuningPlacement]]:
    """Fallback for the (essentially never-hit) case where the exact search space is
    too large: pieces are processed in order and each takes the option that strictly
    improves `_tuning_option_key` the most given the others' choices so far — an
    approximation, not guaranteed optimal (see `_allocate_tuning_exact`)."""
    placements: list[TuningPlacement] = []
    for piece in tunable:
        best_key = _tuning_option_key(values, targets)
        best_delta: dict[str, int] | None = None
        best_placement: TuningPlacement | None = None
        for delta, placement in _piece_tuning_options(piece):
            if placement is None:
                continue
            candidate = _apply_deltas(values, delta)
            key = _tuning_option_key(candidate, targets)
            if key > best_key:
                best_key, best_delta, best_placement = key, delta, placement
        if best_delta is not None and best_placement is not None:
            values = _apply_deltas(values, best_delta)
            placements.append(best_placement)
    return values, placements


def allocate_tuning(
    stats: StatBlock, pieces: Iterable["ArmorPiece"], targets: tuple[StatTarget, ...]
) -> tuple[StatBlock, list[TuningPlacement]]:
    """Choose every tuning-capable piece's tuning (one of its +5/-5 trades, Balanced,
    or nothing) on top of `stats`, chasing `targets` — JOINTLY and exactly whenever the
    search space is small enough (always, in practice; see `_MAX_TUNING_SEARCH_SPACE`),
    falling back to a piece-by-piece greedy approximation only as a safety valve.
    Returns the resulting (pre-clamp) StatBlock and the placements."""
    values = stats.as_dict()
    tunable = [p for p in pieces if p.tuning_trades or p.tuning_balanced]
    if not tunable:
        return stats, []

    search_space = 1
    for p in tunable:
        search_space *= len(_piece_tuning_options(p))

    if search_space <= _MAX_TUNING_SEARCH_SPACE:
        final_values, placements = _allocate_tuning_exact(values, tunable, targets)
    else:
        final_values, placements = _allocate_tuning_greedy(values, tunable, targets)

    return StatBlock.of(**final_values), placements
