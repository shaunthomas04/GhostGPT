"""Main entry point — enumerate and rank builds.

optimize() is pure: same inventory + same request => same ranked results.
"""

import heapq
import itertools
import math

from ghostgpt.build_engine.armor_search import candidates_per_slot
from ghostgpt.build_engine.constraints import meets_stat_constraints, valid_combination
from ghostgpt.build_engine.mod_allocator import allocate
from ghostgpt.build_engine.models import ArmorPiece, ArmorSlot, BuildRequest, BuildResult
from ghostgpt.build_engine.scorer import score
from ghostgpt.build_engine.stat_calculator import combined_base, total_stats

_MAX_COMBINATIONS = 200_000


def optimize(
    inventory: list[ArmorPiece],
    request: BuildRequest,
    top_n: int = 3,
    per_slot_limit: int = 8,
) -> list[BuildResult]:
    """Enumerate valid armor combinations, allocate mods, and return the top builds."""
    candidates = candidates_per_slot(inventory, request, per_slot_limit)
    if any(not candidates.get(slot) for slot in ArmorSlot):
        return []

    # Shrink the per-slot pool until the search space is bounded.
    while per_slot_limit > 2 and math.prod(len(candidates[s]) for s in ArmorSlot) > _MAX_COMBINATIONS:
        per_slot_limit -= 1
        candidates = candidates_per_slot(inventory, request, per_slot_limit)

    # Min-heap of (score, tiebreak, BuildResult) holding the current top_n.
    heap: list[tuple[float, int, BuildResult]] = []
    counter = itertools.count()

    for combo in itertools.product(*(candidates[slot] for slot in ArmorSlot)):
        pieces = list(combo)
        if not valid_combination(pieces, request):
            continue

        base = combined_base(pieces)
        mods, final_stats = allocate(pieces, base, request)
        if not meets_stat_constraints(final_stats, request):
            continue

        build_score = score(final_stats, request)
        if len(heap) < top_n:
            heapq.heappush(
                heap,
                (
                    build_score,
                    next(counter),
                    BuildResult(
                        pieces=pieces,
                        mods=mods,
                        final_stats=final_stats,
                        total_stats=total_stats(final_stats),
                        score=build_score,
                    ),
                ),
            )
        elif build_score > heap[0][0]:
            heapq.heapreplace(
                heap,
                (
                    build_score,
                    next(counter),
                    BuildResult(
                        pieces=pieces,
                        mods=mods,
                        final_stats=final_stats,
                        total_stats=total_stats(final_stats),
                        score=build_score,
                    ),
                ),
            )

    return [entry[2] for entry in sorted(heap, key=lambda e: (-e[0], e[1]))]
