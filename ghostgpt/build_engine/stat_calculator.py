"""Compute final stats from armor + masterworks + mods.

Current sandbox: Armor 3.0 (The Edge of Fate, July 2025; unchanged through the
June 2026 final update). Six stats — weapons, health, class, grenade, super,
melee — each 0-200. There are no tiers: every point counts, with enhanced
effects unlocking past 100. All sandbox constants live here in one place.

ArmorPiece.stats holds the piece's intrinsic stats AS THEY ARE on the item:
masterwork bonuses are baked into the item's stats by the game, so the engine
sums them directly and only layers removable mods (stat mods, tuning) on top.
"""

from ghostgpt.build_engine.models import ArmorPiece, ModAssignment

STAT_NAMES: list[str] = [
    "weapons",
    "health",
    "class",
    "grenade",
    "super",
    "melee",
]

STAT_CAP = 200
BASELINE_THRESHOLD = 100  # enhanced ("overcharged") benefits unlock past this

# Masterworking grants +5 to each of the three stats the piece did NOT roll.
MASTERWORK_EMPTY_STAT_BONUS = 5

MAJOR_MOD_BONUS = 10
MINOR_MOD_BONUS = 5
# Tier 5 tuning socket: transfer 5 points from a donor stat into the tuned stat.
TUNING_BONUS = 5
TUNING_GEAR_TIER = 5
BALANCED_TUNING_BONUS = 1  # +1 to the three lowest stats (not used by the optimizer)

# Archetype name -> (primary stat, secondary stat). Max rolls: primary 30,
# secondary 25, random tertiary 20 (Tier 5 masterworked).
ARCHETYPES: dict[str, tuple[str, str]] = {
    "Brawler": ("melee", "health"),
    "Gunner": ("weapons", "grenade"),
    "Specialist": ("class", "weapons"),
    "Grenadier": ("grenade", "super"),
    "Paragon": ("super", "melee"),
    "Bulwark": ("health", "class"),
}

# Energy cost of general stat mods: stat -> (major_cost, minor_cost)
MOD_ENERGY_COSTS: dict[str, tuple[int, int]] = {
    "weapons": (3, 1),
    "health": (3, 1),
    "class": (3, 1),
    "grenade": (3, 1),
    "super": (3, 1),
    "melee": (3, 1),
}


def combined_base(pieces: list[ArmorPiece]) -> dict[str, int]:
    """Sum of intrinsic piece stats (masterwork already baked in by the game)."""
    totals = {stat: 0 for stat in STAT_NAMES}
    for piece in pieces:
        for stat in STAT_NAMES:
            totals[stat] += piece.stats.get(stat, 0)
    return totals


def projected_masterwork_gain(piece: ArmorPiece) -> dict[str, int]:
    """What masterworking this piece WOULD add: +5 to each unrolled stat.
    Empty for already-masterworked pieces. Useful for recommendations."""
    if piece.is_masterworked:
        return {}
    return {
        stat: MASTERWORK_EMPTY_STAT_BONUS
        for stat in STAT_NAMES
        if piece.stats.get(stat, 0) == 0
    }


def apply_mods(stats: dict[str, int], mods: list[ModAssignment]) -> dict[str, int]:
    final = dict(stats)
    for mod in mods:
        final[mod.stat] = final.get(mod.stat, 0) + mod.bonus
        if mod.from_stat:
            final[mod.from_stat] = final.get(mod.from_stat, 0) - mod.bonus
    return final


def effective(value: int) -> int:
    """Stat value that actually grants benefits (capped at 200, floored at 0)."""
    return max(0, min(value, STAT_CAP))


def total_stats(stats: dict[str, int]) -> int:
    return sum(effective(stats.get(stat, 0)) for stat in STAT_NAMES)
