"""Score and order complete builds against the request's ordered stat targets.

A build is ranked by how well it reaches each target, in priority order: progress toward
the first target's goal, then the second, and so on, with total stats as the final
tie-break. Progress is CAPPED at the goal — hitting 100 health scores the same as 130,
so once a target is met the ranking moves on to the next one rather than over-investing.
Deterministic (CLAUDE.md): the same inputs always rank the same way; the LLM never
decides ordering.
"""

from ghostgpt.build_engine.mod_allocator import StatTarget
from ghostgpt.build_engine.stat_calculator import StatBlock


def rank_key(stats: StatBlock, targets: tuple[StatTarget, ...]) -> tuple[int, ...]:
    """Descending-sort key for a final stat block: capped progress toward each target in
    order, then the grand total. Sort a list of builds by this key `reverse=True` for
    best-first. With no targets, builds rank by total (the best all-round set)."""
    return tuple(min(stats.get(stat), goal) for stat, goal in targets) + (stats.total(),)
