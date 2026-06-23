"""Re-stat an existing build: keep the exotic, subclass, and mods the player likes, and
search all their armor for the set that best hits a new stat distribution.

This is the engine's entry point and the embodiment of CLAUDE.md's core rule — the LLM
turns "give me 100 health and 100 grenade, then super" into a `StatOptimizationRequest`;
everything here is deterministic enumeration and ranking with no LLM and no network:

    request + owned ArmorPieces
      → candidates_by_slot   (filter to class/slot, pin exotic, Pareto-prune)
      → for each armor combination:
            combined base + allocate stat mods (minimums, then priority)
      → drop infeasible, rank by the player's priorities
      → top-N BuildResults

v1 lever set: per-piece base (archetype + masterwork) and one stat mod per piece.
Tier-5 tuning is modelled on `ArmorPiece` (gear_tier) but not yet applied — a later
pass can fold it into `mod_allocator` without changing this interface.
"""

from dataclasses import dataclass, field
from itertools import product
from math import prod

from ghostgpt.build_engine.armor import ARMOR_SLOTS, ArmorPiece
from ghostgpt.build_engine.armor_search import candidates_by_slot
from ghostgpt.build_engine.constraints import is_valid_set, meets_minimums
from ghostgpt.build_engine.mod_allocator import ModPlacement, allocate
from ghostgpt.build_engine.scorer import rank_key
from ghostgpt.build_engine.stat_calculator import (
    STAT_NAMES,
    StatBlock,
    best_affordable_mod,
)

# Safety valve: with Pareto pruning the search is normally tiny (a handful of pieces
# per slot), but guard against a pathological inventory rather than hang a chat turn.
MAX_COMBINATIONS = 2_000_000


class BuildEngineError(ValueError):
    """A request the engine can't satisfy structurally (bad class, exotic not found, …).
    Distinct from 'no build meets the minimums', which returns an empty result list."""


@dataclass(frozen=True, slots=True)
class StatOptimizationRequest:
    """What the LLM produces from the player's words; what the engine consumes.

    `locked_exotic_instance_id` is the exotic armor piece to build around (its slot is
    pinned to it). `minimums` are hard floors; `priorities` order the stats to maximize
    once the floors are met (first is most important). Both reference the six Armor 3.0
    stats by name."""

    class_name: str
    locked_exotic_instance_id: str
    minimums: dict[str, int] = field(default_factory=dict)
    priorities: tuple[str, ...] = ()
    max_results: int = 5

    def __post_init__(self) -> None:
        if self.class_name not in {"titan", "hunter", "warlock"}:
            raise BuildEngineError(f"unknown class {self.class_name!r}")
        for stat in {*self.minimums, *self.priorities}:
            if stat not in STAT_NAMES:
                raise BuildEngineError(f"unknown stat {stat!r}; expected one of {STAT_NAMES}")


@dataclass(frozen=True, slots=True)
class BuildResult:
    """One ranked build: the five pieces to equip, the final stats they reach, and where
    each stat mod went (so the explanation layer can tell the player what to socket)."""

    pieces: tuple[ArmorPiece, ...]
    stats: StatBlock
    mod_placements: tuple[ModPlacement, ...]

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
        }


def _mod_pool(pieces: tuple[ArmorPiece, ...]) -> list[int]:
    """The stat-mod value each piece can host given its spare energy (0 if none)."""
    return [(m[0] if (m := best_affordable_mod(p.available_energy)) else 0) for p in pieces]


def optimize(
    request: StatOptimizationRequest, pieces: list[ArmorPiece]
) -> list[BuildResult]:
    """Rank the player's armor for `request`. Returns best-first BuildResults (up to
    `max_results`); an empty list means no set could meet the minimums. Raises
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

    by_slot = candidates_by_slot(pieces, request.class_name, locked)
    slot_lists = [by_slot[slot] for slot in ARMOR_SLOTS]
    if any(not options for options in slot_lists):
        return []  # a slot has no usable piece → can't assemble a set

    combos = prod(len(options) for options in slot_lists)
    if combos > MAX_COMBINATIONS:
        raise BuildEngineError(
            f"{combos:,} combinations exceeds the {MAX_COMBINATIONS:,} cap — "
            "add stat minimums or masterwork more armor to narrow the search"
        )

    results: list[BuildResult] = []
    for combo in product(*slot_lists):
        if not is_valid_set(list(combo)):
            continue
        base = sum((p.base for p in combo), StatBlock())
        allocated = allocate(base, _mod_pool(combo), request.minimums, request.priorities)
        if allocated is None:
            continue  # minimums unreachable for this set
        final = allocated[0].clamped()
        if not meets_minimums(final, request.minimums):
            continue
        results.append(BuildResult(combo, final, tuple(allocated[1])))

    results.sort(key=lambda r: rank_key(r.stats, request.priorities), reverse=True)
    return results[: request.max_results]
