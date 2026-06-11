"""Filter and rank armor from inventory into per-slot candidate lists.

Pruning keeps enumeration tractable: per slot we keep the top-K pieces by a
weighted-stat heuristic plus a small number of exotics. If a preferred exotic
is requested, its slot is restricted to that exotic so every enumerated
combination includes it.

In Armor 3.0 class items roll stats like every other slot, so no slot is
special-cased.
"""

from ghostgpt.build_engine.models import ArmorPiece, ArmorSlot, BuildRequest
from ghostgpt.build_engine.scorer import stat_weights
from ghostgpt.build_engine.stat_calculator import STAT_NAMES, TUNING_GEAR_TIER

_EXOTICS_PER_SLOT = 2


def _heuristic(piece: ArmorPiece, weights: dict[str, float]) -> float:
    value = sum(weights[stat] * piece.stats.get(stat, 0) for stat in STAT_NAMES)
    if piece.gear_tier >= TUNING_GEAR_TIER:
        value += 5.0 * max(weights.values())  # tuning socket ≈ +5 to the top stat
    return value


def usable_by(piece: ArmorPiece, character_class: str) -> bool:
    return piece.class_type in (character_class, "any")


def candidates_per_slot(
    inventory: list[ArmorPiece],
    request: BuildRequest,
    per_slot_limit: int = 8,
) -> dict[ArmorSlot, list[ArmorPiece]]:
    weights = stat_weights(request)
    wanted_exotic = (request.preferred_exotic or "").casefold()
    result: dict[ArmorSlot, list[ArmorPiece]] = {}

    for slot in ArmorSlot:
        pool = [p for p in inventory if p.slot == slot and usable_by(p, request.character_class)]
        pool.sort(key=lambda p: (-_heuristic(p, weights), p.instance_id))

        legendaries = [p for p in pool if not p.is_exotic]
        exotics = [p for p in pool if p.is_exotic]
        matching_exotics = [p for p in exotics if wanted_exotic and wanted_exotic in p.name.casefold()]

        if matching_exotics:
            # Force the preferred exotic: nothing else competes for this slot.
            result[slot] = matching_exotics[:_EXOTICS_PER_SLOT]
        else:
            chosen = legendaries[:per_slot_limit]
            if not wanted_exotic:
                chosen = exotics[:_EXOTICS_PER_SLOT] + chosen
            result[slot] = chosen or exotics[:_EXOTICS_PER_SLOT]

    return result
