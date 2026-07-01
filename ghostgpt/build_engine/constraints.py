"""Hard structural rules a candidate build must satisfy before it's scored.

A legal loadout is exactly one piece per slot with at most one exotic. Stat targets are
goals (soft), handled by the allocator and scorer — not hard filters — so the only thing
that disqualifies a build here is an illegal armor set. Pure predicate, no I/O.
"""

from ghostgpt.build_engine.armor import ARMOR_SLOTS, ArmorPiece


def is_valid_set(pieces: list[ArmorPiece]) -> bool:
    """True when `pieces` is a legal armor set: exactly one piece in each of the five
    slots, no slot repeated, and no more than one exotic."""
    if len(pieces) != len(ARMOR_SLOTS):
        return False
    if {p.slot for p in pieces} != set(ARMOR_SLOTS):
        return False
    return sum(1 for p in pieces if p.is_exotic) <= 1
