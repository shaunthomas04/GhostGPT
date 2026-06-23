"""Hard rules a candidate build must satisfy before it's ever scored.

Two kinds: structural (a legal loadout is exactly one piece per slot with at most one
exotic) and the request's own minimums. Anything that fails here is discarded, not
ranked — so the scorer only ever sees valid builds. Pure predicates, no I/O.
"""

from ghostgpt.build_engine.armor import ARMOR_SLOTS, ArmorPiece
from ghostgpt.build_engine.stat_calculator import StatBlock


def is_valid_set(pieces: list[ArmorPiece]) -> bool:
    """True when `pieces` is a legal armor set: exactly one piece in each of the five
    slots, no slot repeated, and no more than one exotic."""
    if len(pieces) != len(ARMOR_SLOTS):
        return False
    if {p.slot for p in pieces} != set(ARMOR_SLOTS):
        return False
    return sum(1 for p in pieces if p.is_exotic) <= 1


def meets_minimums(stats: StatBlock, minimums: dict[str, int]) -> bool:
    """True when every requested minimum is met (stats not listed are unconstrained)."""
    return all(stats.get(stat) >= floor for stat, floor in minimums.items())
