"""Reduce the player's owned armor to the candidates worth enumerating.

Two jobs: filter to the relevant pieces (right class, right slot, exotic slot pinned to
the locked piece, other slots legendaries only — a build has at most one exotic), and
prune each slot to its Pareto frontier so the optimizer enumerates a few strong pieces
per slot instead of the whole vault. Pure; no I/O, no LLM.

Pruning compares pieces on what the optimizer can actually use: the six base stats and
the strongest stat mod the piece's spare energy can host. A piece beaten on every one
of those by another in the same slot can never produce a better build, so it's dropped.
"""

from ghostgpt.build_engine.armor import ARMOR_SLOTS, ArmorPiece
from ghostgpt.build_engine.stat_calculator import STAT_NAMES, best_affordable_mod


def _mod_capability(piece: ArmorPiece) -> int:
    """The value (10/5/0) of the best stat mod this piece's spare energy can host — the
    only way energy matters to the optimizer, so it's what pruning compares on."""
    mod = best_affordable_mod(piece.available_energy)
    return mod[0] if mod else 0


def _profile(piece: ArmorPiece) -> tuple[int, ...]:
    return tuple(piece.base.get(s) for s in STAT_NAMES) + (_mod_capability(piece),)


def prune_dominated(pieces: list[ArmorPiece]) -> list[ArmorPiece]:
    """Keep the Pareto frontier: drop any piece another piece beats-or-ties on every
    base stat AND mod capability while strictly beating it on at least one. One
    representative of each identical profile is kept."""
    profiles = [(_profile(p), p) for p in pieces]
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
    pieces: list[ArmorPiece], class_name: str, locked_exotic: ArmorPiece
) -> dict[str, list[ArmorPiece]]:
    """Per-slot candidate lists for the class: the locked exotic alone fills its slot;
    every other slot gets that class's non-exotic pieces, Pareto-pruned."""
    by_slot: dict[str, list[ArmorPiece]] = {slot: [] for slot in ARMOR_SLOTS}
    for piece in pieces:
        if piece.class_name == class_name and piece.slot in by_slot:
            by_slot[piece.slot].append(piece)

    result: dict[str, list[ArmorPiece]] = {}
    for slot in ARMOR_SLOTS:
        if slot == locked_exotic.slot:
            result[slot] = [locked_exotic]
        else:
            result[slot] = prune_dominated([p for p in by_slot[slot] if not p.is_exotic])
    return result
