"""Re-stat an existing build: keep the exotic, subclass, and mods the player likes, and
search all their armor for the set that best hits a new stat distribution.

This is the engine's entry point and the embodiment of CLAUDE.md's core rule — the LLM
turns "give me 100 health and 100 grenade, then super" into an ordered list of stat
TARGETS on a `StatOptimizationRequest`; everything here is deterministic enumeration and
ranking with no LLM and no network:

    request + owned ArmorPieces
      → candidates_by_slot   (filter to class/slot, pin exotic, Pareto-prune)
      → for each armor combination:
            combined base + allocate stat mods toward the targets, in order
            + allocate tuning (each Tier 5 piece's +5/-5 trade or Balanced)
            + allocate artifice (each artifice piece's free +3 Forged mod)
      → rank by how well each set reaches the targets (capped progress, then total)
      → top-N BuildResults

Targets are GOALS, not hard constraints, so every legal set is ranked and the closest
ones win — the engine never comes back empty because a goal was unreachable.

Lever set: per-piece base (archetype + masterwork), one stat mod per piece, the
piece's tuning socket, and the artifice +3 socket (both data-driven per piece — see
`ArmorPiece.tuning_trades` / `ArmorPiece.is_artifice`).
"""

from dataclasses import dataclass
from itertools import product
from math import prod

from ghostgpt.build_engine.armor import ARMOR_SLOTS, ArmorPiece
from ghostgpt.build_engine.armor_search import candidates_by_slot
from ghostgpt.build_engine.constraints import is_valid_set
from ghostgpt.build_engine.mod_allocator import (
    ArtificePlacement,
    ModPlacement,
    StatTarget,
    TuningPlacement,
    allocate,
    allocate_artifice,
    allocate_tuning,
)
from ghostgpt.build_engine.scorer import rank_key
from ghostgpt.build_engine.stat_calculator import (
    STAT_NAMES,
    StatBlock,
    best_affordable_mod,
)

# Safety valve: request-aware Pareto pruning normally leaves a handful of pieces per
# slot, but if a big, diverse inventory still multiplies past this, we trim each slot to
# its most promising pieces rather than hang a chat turn (or error).
MAX_COMBINATIONS = 2_000_000


class BuildEngineError(ValueError):
    """A request the engine can't satisfy structurally (bad class, exotic not found, …).
    Distinct from an empty result list, which just means no armor filled some slot."""


def _cap_search_space(
    slot_lists: list[list[ArmorPiece]], targets: tuple[StatTarget, ...]
) -> list[list[ArmorPiece]]:
    """Ensure the combinations stay under MAX_COMBINATIONS. If the Pareto-pruned lists
    still multiply past the cap, keep only the top pieces per slot by relevance (targeted
    stats, then total) — a graceful degradation, since the frontier is already pruned so
    the trimmed pieces are the least promising for this request."""
    if prod(len(options) for options in slot_lists) <= MAX_COMBINATIONS:
        return slot_lists
    free = [i for i, options in enumerate(slot_lists) if len(options) > 1]
    if not free:
        return slot_lists
    per_slot = max(1, int(MAX_COMBINATIONS ** (1 / len(free))))

    def relevance(piece: ArmorPiece) -> tuple[int, int]:
        return (sum(piece.base.get(stat) for stat, _ in targets), piece.base.total())

    capped = list(slot_lists)
    for i in free:
        capped[i] = sorted(slot_lists[i], key=relevance, reverse=True)[:per_slot]
    return capped


@dataclass(frozen=True, slots=True)
class StatOptimizationRequest:
    """What the LLM produces from the player's words; what the engine consumes.

    `locked_exotic_instance_id` is the exotic armor piece to build around (its slot is
    pinned to it). `targets` is an ORDERED list of (stat, value) goals — the stats to aim
    for and the value to reach on each, most important first. The engine gets each stat
    as close to its goal as it can, in order (to "maximize" a stat, aim high, e.g. 200).
    Stats are the six Armor 3.0 names."""

    class_name: str
    locked_exotic_instance_id: str
    targets: tuple[StatTarget, ...] = ()
    max_results: int = 5

    def __post_init__(self) -> None:
        if self.class_name not in {"titan", "hunter", "warlock"}:
            raise BuildEngineError(f"unknown class {self.class_name!r}")
        for stat, value in self.targets:
            if stat not in STAT_NAMES:
                raise BuildEngineError(f"unknown stat {stat!r}; expected one of {STAT_NAMES}")
            if value < 0:
                raise BuildEngineError(f"target for {stat!r} must be non-negative")


@dataclass(frozen=True, slots=True)
class BuildResult:
    """One ranked build: the five pieces to equip, the final stats they reach, where
    each stat mod went, and each piece's chosen tuning (so the explanation layer can
    tell the player what to socket)."""

    pieces: tuple[ArmorPiece, ...]
    stats: StatBlock
    mod_placements: tuple[ModPlacement, ...]
    tuning_placements: tuple[TuningPlacement, ...] = ()
    artifice_placements: tuple[ArtificePlacement, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "stats": self.stats.as_dict(),
            "total": self.stats.total(),
            "pieces": [
                {"slot": p.slot, "name": p.name, "instance_id": p.instance_id,
                 "exotic": p.is_exotic}
                for p in self.pieces
            ],
            "mods": [{"stat": stat, "value": value} for stat, value in self.mod_placements],
            "tuning": [
                {"instance_id": iid, "plus": plus, "minus": minus}
                for iid, plus, minus in self.tuning_placements
            ],
            "artifice": [
                {"instance_id": iid, "stat": stat}
                for iid, stat in self.artifice_placements
            ],
        }


def _mod_pool(pieces: tuple[ArmorPiece, ...]) -> list[int]:
    """The stat-mod value each piece can host given its spare energy (0 if none)."""
    return [(m[0] if (m := best_affordable_mod(p.available_energy)) else 0) for p in pieces]


def optimize(
    request: StatOptimizationRequest, pieces: list[ArmorPiece]
) -> list[BuildResult]:
    """Rank the player's armor for `request`. Returns best-first BuildResults (up to
    `max_results`); an empty list means no armor filled some slot. Raises
    BuildEngineError for a structurally impossible request."""
    locked = next(
        (p for p in pieces if p.instance_id == request.locked_exotic_instance_id), None
    )
    if locked is None:
        raise BuildEngineError(
            f"locked exotic {request.locked_exotic_instance_id!r} not in inventory"
        )
    if not locked.is_exotic:
        raise BuildEngineError(f"{locked.name!r} is not an exotic")
    if locked.class_name != request.class_name:
        raise BuildEngineError(
            f"{locked.name!r} is a {locked.class_name} item, not {request.class_name}"
        )

    # Prune each slot over only the stats this request targets — a focused ask (e.g.
    # "max super") collapses to a few candidates per slot, which is what keeps the search
    # tractable no matter how large the vault is.
    relevant = tuple(dict.fromkeys(stat for stat, _ in request.targets))
    by_slot = candidates_by_slot(pieces, request.class_name, locked, relevant)
    slot_lists = [by_slot[slot] for slot in ARMOR_SLOTS]
    if any(not options for options in slot_lists):
        return []  # a slot has no usable piece → can't assemble a set

    slot_lists = _cap_search_space(slot_lists, request.targets)

    results: list[BuildResult] = []
    for combo in product(*slot_lists):
        if not is_valid_set(list(combo)):
            continue
        base = sum((p.base for p in combo), StatBlock())
        modded, placements = allocate(base, _mod_pool(combo), request.targets)
        tuned, tuning = allocate_tuning(modded, combo, request.targets)
        final, artifice = allocate_artifice(tuned, combo, request.targets)
        results.append(
            BuildResult(
                combo, final.clamped(), tuple(placements), tuple(tuning), tuple(artifice)
            )
        )

    results.sort(key=lambda r: rank_key(r.stats, request.targets), reverse=True)
    return results[: request.max_results]
