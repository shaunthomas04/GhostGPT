"""Score and order complete builds.

A build that meets the requested minimums is ranked purely by the player's stated
priorities: maximize the first priority stat, break ties on the second, and so on,
falling back to total stats. Deterministic — the same inputs always rank the same way
(CLAUDE.md), so the LLM never decides ordering.
"""

from ghostgpt.build_engine.stat_calculator import STAT_NAMES, StatBlock


def rank_key(stats: StatBlock, priorities: tuple[str, ...]) -> tuple[int, ...]:
    """Descending-sort key for a final stat block: the priority stats in order, then
    every remaining stat (canonical order) as a tie-break, then the grand total. Sort a
    list of builds by this key `reverse=True` to get best-first."""
    ordered = list(priorities) + [s for s in STAT_NAMES if s not in priorities]
    return tuple(stats.get(s) for s in ordered) + (stats.total(),)
