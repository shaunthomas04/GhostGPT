"""Reduce the player's owned armor to the candidates worth enumerating.

Two jobs: filter to the relevant pieces (right class, right slot, exotic slot pinned to
the locked piece, other slots legendaries only — a build has at most one exotic), and
prune each slot to its Pareto frontier so the optimizer enumerates a few strong pieces
per slot instead of the whole vault. Pure; no I/O, no LLM.

Pruning is REQUEST-AWARE: it compares pieces only on what the current request can use —
the stats being targeted, the total (the ranking tie-break), and the strongest stat mod
the piece's spare energy can host. A piece beaten on all of those by another in the same
slot can never produce a better build for THIS request, so it's dropped. Comparing on
just the targeted stats (instead of all six) collapses the frontier dramatically for a
focused ask like "max super" — which is what keeps the search from blowing up.
"""

from ghostgpt.build_engine.armor import ARMOR_SLOTS, ArmorPiece
from ghostgpt.build_engine.stat_calculator import best_affordable_mod

# Only Tier 4+ LEGENDARY armor is eligible for the optimizer to choose (owner decision
# 2026-08-03): legacy pre-Edge-of-Fate gear (gearTier 0, including artifice armor) and
# Tier 1-3 pieces are excluded from candidacy entirely, since real players own many
# interchangeable legendary rolls and are on Tier 5 (or at worst Tier 4) gear by now.
# Deliberately NOT applied to the exotic slot (see candidates_by_slot) — exotics are a
# small, often-irreplaceable pool where an older/ungraded roll can still be the best
# one owned, unlike legendaries.
MIN_GEAR_TIER = 4


def _mod_capability(piece: ArmorPiece) -> int:
    """The value (10/5/0) of the best stat mod this piece's spare energy can host — the
    only way energy matters to the optimizer, so it's what pruning compares on."""
    mod = best_affordable_mod(piece.available_energy)
    return mod[0] if mod else 0


def _profile(
    piece: ArmorPiece,
    relevant_stats: tuple[str, ...],
    relevant_sets: tuple[int, ...] = (),
) -> tuple[int, ...]:
    """The dimensions that decide ranking for this request: each targeted stat, the
    total (the scorer's tie-break), mod capability, tuning capability — whether the
    piece can tune (+5) toward each targeted stat, and whether it has Balanced (+1
    all, the only tuning that moves the total) — and membership in each REQUESTED
    armor set (set count outranks stats, so a set piece must never be dominated by a
    statier non-set piece). Without these, a statier piece would wrongly dominate one
    that ranks higher for this request."""
    plus_stats = {plus for plus, _ in piece.tuning_trades}
    return (
        tuple(piece.base.get(s) for s in relevant_stats)
        + (piece.base.total(), _mod_capability(piece))
        + tuple(1 if s in plus_stats else 0 for s in relevant_stats)
        + (1 if piece.tuning_balanced else 0,)
        + tuple(1 if piece.set_hash == s else 0 for s in relevant_sets)
    )


def prune_dominated(
    pieces: list[ArmorPiece],
    relevant_stats: tuple[str, ...] = (),
    relevant_sets: tuple[int, ...] = (),
) -> list[ArmorPiece]:
    """Keep the Pareto frontier over the request-relevant dimensions: drop any piece
    another beats-or-ties on every dimension while strictly beating it on at least one.
    One representative of each identical profile is kept."""
    profiles = [(_profile(p, relevant_stats, relevant_sets), p) for p in pieces]
    kept: list[ArmorPiece] = []
    for i, (vec, piece) in enumerate(profiles):
        dominated = any(
            all(a >= b for a, b in zip(other, vec)) and other != vec
            for j, (other, _) in enumerate(profiles)
            if j != i
        )
        if dominated:
            continue
        # Keep only the first of several identical profiles, so ties don't multiply.
        if any(other == vec for other, _ in profiles[:i]):
            continue
        kept.append(piece)
    return kept


def candidates_by_slot(
    pieces: list[ArmorPiece],
    class_name: str,
    locked_exotic: ArmorPiece,
    relevant_stats: tuple[str, ...] = (),
    relevant_sets: tuple[int, ...] = (),
) -> dict[str, list[ArmorPiece]]:
    """Per-slot candidate lists for the class. The exotic's slot gets EVERY owned copy of
    that exotic (matched by item hash, at ANY gear tier — see below), Pareto-pruned — so
    the optimizer can pick the best-rolled copy, not just the one currently equipped.
    EXCEPTION: an exotic CLASS item is pinned to the exact equipped instance — those roll
    random exotic perk columns (Spirit combos), so copies are not interchangeable and a
    stat upgrade could silently trade away the perks the player built around. Every other
    slot gets that class's non-exotic pieces, Tier 4+ only (see MIN_GEAR_TIER) and
    Pareto-pruned. All pruning is over the targeted stats.

    The Tier 4+ floor applies ONLY to the non-exotic slots, not the exotic slot: exotics
    are a small, often hard-to-replace pool (unlike legendaries, where a player has many
    interchangeable rolls and modern ones are a safe default), so an older or
    ungraded-tier copy that happens to be the best roll is still worth offering — the
    player's currently-equipped exotic is always kept regardless of its tier either way."""
    by_slot: dict[str, list[ArmorPiece]] = {slot: [] for slot in ARMOR_SLOTS}
    for piece in pieces:
        if piece.class_name == class_name and piece.slot in by_slot:
            by_slot[piece.slot].append(piece)

    result: dict[str, list[ArmorPiece]] = {}
    for slot in ARMOR_SLOTS:
        if slot == locked_exotic.slot:
            if slot == "class":
                result[slot] = [locked_exotic]
                continue
            copies = [
                p for p in by_slot[slot]
                if p.is_exotic and p.item_hash == locked_exotic.item_hash
            ]
            result[slot] = prune_dominated(copies or [locked_exotic], relevant_stats, relevant_sets)
        else:
            legendaries = [
                p for p in by_slot[slot] if not p.is_exotic and p.gear_tier >= MIN_GEAR_TIER
            ]
            result[slot] = prune_dominated(legendaries, relevant_stats, relevant_sets)
    return result
