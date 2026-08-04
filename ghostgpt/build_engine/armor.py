"""The armor model the optimizer ranks over — one immutable piece per inventory item.

Pure data: no I/O, no LLM. A separate adapter (live, later) translates Bungie's
profile + stats + sockets into these; the optimizer only ever sees `ArmorPiece`s, so
it stays fully REPL- and test-able (CLAUDE.md: the engine runs with no network).

`base` is the piece's FIXED contribution — its three archetype-rolled stats plus
masterwork — already with the currently-equipped stat mod and tuning stripped off
(see `stat_calculator.strip_to_base`). The optimizer is what chooses the stat mod and
tuning on top of `base`, so those must not be baked in here.
"""

from dataclasses import dataclass

from ghostgpt.build_engine.stat_calculator import StatBlock

# DestinyInventoryBucket hashes for the five armor slots (stable Bungie values).
ARMOR_BUCKETS: dict[int, str] = {
    3448274439: "helmet",
    3551918588: "arms",
    14239492: "chest",
    20886954: "legs",
    1585787867: "class",
}
# Equip order, matching the character sheet top-to-bottom.
ARMOR_SLOTS: tuple[str, ...] = ("helmet", "arms", "chest", "legs", "class")


def slot_for_bucket(bucket_hash: int) -> str | None:
    """The armor slot a bucket hash maps to, or None if it isn't an armor bucket."""
    return ARMOR_BUCKETS.get(bucket_hash)


@dataclass(frozen=True, slots=True)
class ArmorPiece:
    """One owned armor piece, with everything the optimizer needs to place mods on it.

    `energy_capacity` is the piece's total energy; `reserved_energy` is what the build's
    kept functional mods already consume — so `available_energy` is what's left for a
    stat mod. `gear_tier` (0 legacy, 1–5 new system) is informational; what the tuning
    socket can actually hold is data-driven per piece:

    `tuning_trades` are the (plus_stat, minus_stat) trades this piece's tuning socket
    offers (+5/-5; verified live: a Tier 5 piece trades TOWARD one fixed stat, with all
    five other stats as the minus options). `tuning_balanced` is whether the +1-to-all
    Balanced Tuning plug is available. Both come from the socket's reusable plugs, so
    lower-tier pieces without an unlocked tuning socket simply have no options.

    Only Tier 4+ gear is ever offered to the optimizer as a candidate (owner decision
    2026-08-03 — see `armor_search.MIN_GEAR_TIER`), so legacy pre-Edge-of-Fate armor
    (including artifice armor) never gets this far except as the player's currently
    locked-in exotic."""

    instance_id: str
    name: str
    slot: str  # one of ARMOR_SLOTS
    class_name: str  # "titan" | "hunter" | "warlock"
    is_exotic: bool
    base: StatBlock
    gear_tier: int = 1
    energy_capacity: int = 10
    reserved_energy: int = 0
    item_hash: int = 0  # the item's definition hash — all copies of one exotic share it
    set_hash: int = 0  # the armor set (set-bonus system) this piece belongs to; 0 = none
    tuning_trades: tuple[tuple[str, str], ...] = ()  # (plus_stat, minus_stat) options
    tuning_balanced: bool = False

    def __post_init__(self) -> None:
        if self.slot not in ARMOR_SLOTS:
            raise ValueError(f"unknown armor slot {self.slot!r}; expected one of {ARMOR_SLOTS}")

    @property
    def available_energy(self) -> int:
        """Energy left for a stat mod after the kept functional mods (never negative)."""
        return max(0, self.energy_capacity - self.reserved_energy)
