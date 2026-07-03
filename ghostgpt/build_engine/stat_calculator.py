"""Armor 3.0 stat math — the deterministic core the optimizer builds on.

Every constant here was verified against live Bungie data (see the probes that
seeded this module): the six stat hashes, the single stat-mod socket per piece, mod
values and energy costs, and the Tier-5 tuning lever. Nothing in this file does I/O
or touches an LLM — it's pure value math over `StatBlock`s.

The Armor 3.0 sandbox (The Edge of Fate, July 2025): six stats — weapons, health,
class, grenade, super, melee — each 0–200, no tiers (every point counts, enhanced
effects unlock past 100). A piece's final stats decompose as:

    final = base                      # 3 archetype-rolled stats + masterwork,
                                      #   already baked into the live stat component
          + one stat mod             # major +10 (3 energy) OR minor +5 (1 energy),
                                      #   in the single general mod socket
          + tuning                   # Tier 5: move +5 from one stat to another;
                                      #   lower tiers: Balanced (+1 to all)

The optimizer chooses the stat mod and the tuning; `base` is fixed per piece. We
derive `base` by stripping the *currently equipped* swappable plugs off the live
stats (see `strip_to_base`) rather than recomputing masterwork — masterwork's
contribution varies by tier/plug, but it's already included in the live stats, so
subtraction is exact and assumption-free.
"""

from dataclasses import dataclass

# ── Stats ─────────────────────────────────────────────────────────────────────

# Canonical order (matches the in-game character sheet). Indices into StatBlock.
STAT_NAMES: tuple[str, ...] = ("weapons", "health", "class", "grenade", "super", "melee")
_STAT_INDEX: dict[str, int] = {name: i for i, name in enumerate(STAT_NAMES)}

# DestinyStatDefinition hashes for the six Armor 3.0 stats (verified live).
STAT_HASHES: dict[str, int] = {
    "weapons": 2996146975,
    "health": 392767087,
    "class": 1943323491,
    "grenade": 1735777505,
    "super": 144602215,
    "melee": 4244567218,
}
STAT_HASH_TO_NAME: dict[int, str] = {h: n for n, h in STAT_HASHES.items()}

STAT_MIN = 0
STAT_MAX = 200

# Stat mods occupy the single general mod socket (one per piece). Verified values
# and energy costs: a major adds +10 for 3 energy, a minor +5 for 1 energy.
STAT_MOD_MAJOR_VALUE = 10
STAT_MOD_MAJOR_COST = 3
STAT_MOD_MINOR_VALUE = 5
STAT_MOD_MINOR_COST = 1

# Tier-5 tuning moves this many points from one stat to another (cost 0); "Balanced
# Tuning" instead adds +1 to every stat (cost 0). Which options a given piece actually
# has is data-driven from its tuning socket's reusable plugs (see `armor_adapter.
# tuning_socket_options`) — verified live: legendaries trade toward one fixed stat,
# exotic class items offer every pair, and below Tier 5 the socket shows up locked.
TUNING_TRADE = 5
TUNING_BALANCED = 1
# Gear tier (1–5) at or above which a piece has the point-moving tuning socket.
TUNING_TRADE_MIN_TIER = 5

# Legacy artifice armor (survived into Armor 3.0, verified live): a zero-cost socket
# holding one "X Forged" mod worth +3 to a single stat of the player's choice.
ARTIFICE_BONUS = 3


@dataclass(frozen=True, slots=True)
class StatBlock:
    """An immutable six-stat vector (weapons, health, class, grenade, super, melee),
    stored in STAT_NAMES order. All arithmetic returns a new block; nothing mutates."""

    values: tuple[int, int, int, int, int, int] = (0, 0, 0, 0, 0, 0)

    @classmethod
    def of(cls, **stats: int) -> "StatBlock":
        """Build from keyword stats, e.g. StatBlock.of(weapons=30, super=25). Unnamed
        stats default to 0. Raises on an unknown stat name (typo protection)."""
        for name in stats:
            if name not in _STAT_INDEX:
                raise KeyError(f"unknown stat {name!r}; expected one of {STAT_NAMES}")
        return cls(tuple(int(stats.get(name, 0)) for name in STAT_NAMES))  # type: ignore[arg-type]

    @classmethod
    def from_hash_values(cls, by_hash: dict[int, int]) -> "StatBlock":
        """Build from a {stat hash: value} map (as the Bungie stats component gives
        it). Hashes outside the six armor stats are ignored."""
        out = {STAT_HASH_TO_NAME[h]: v for h, v in by_hash.items() if h in STAT_HASH_TO_NAME}
        return cls.of(**out)

    def get(self, name: str) -> int:
        return self.values[_STAT_INDEX[name]]

    def with_delta(self, name: str, delta: int) -> "StatBlock":
        """A copy with `delta` added to one stat (no clamping — callers clamp once at
        the end so intermediate trades aren't silently floored/capped)."""
        i = _STAT_INDEX[name]
        return StatBlock(self.values[:i] + (self.values[i] + delta,) + self.values[i + 1:])  # type: ignore[operator]

    def __add__(self, other: "StatBlock") -> "StatBlock":
        return StatBlock(tuple(a + b for a, b in zip(self.values, other.values)))  # type: ignore[arg-type]

    def __sub__(self, other: "StatBlock") -> "StatBlock":
        return StatBlock(tuple(a - b for a, b in zip(self.values, other.values)))  # type: ignore[arg-type]

    def clamped(self) -> "StatBlock":
        """Clamp every stat into [STAT_MIN, STAT_MAX]. Apply once after all mods and
        tuning — Armor 3.0 stats can't go below 0 or above 200."""
        return StatBlock(tuple(min(STAT_MAX, max(STAT_MIN, v)) for v in self.values))  # type: ignore[arg-type]

    def total(self) -> int:
        return sum(self.values)

    def priority_key(self, order: tuple[str, ...]) -> tuple[int, ...]:
        """The stat values in the caller's priority order — the lexicographic sort key
        for "maximize weapons, then super, then melee". Sort builds by this key
        descending to rank them."""
        return tuple(self.get(name) for name in order)

    def as_dict(self) -> dict[str, int]:
        return {name: self.get(name) for name in STAT_NAMES}


# ── Mods & tuning ─────────────────────────────────────────────────────────────


def stat_mod_value(major: bool) -> int:
    return STAT_MOD_MAJOR_VALUE if major else STAT_MOD_MINOR_VALUE


def stat_mod_cost(major: bool) -> int:
    return STAT_MOD_MAJOR_COST if major else STAT_MOD_MINOR_COST


def best_affordable_mod(leftover_energy: int) -> tuple[int, int] | None:
    """The strongest stat mod that fits in `leftover_energy`, as (stat value, energy
    cost): a major (+10) if 3+ energy is free, else a minor (+5) if 1+, else None.
    `leftover_energy` is the piece's capacity minus the energy already reserved by the
    functional mods we're preserving."""
    if leftover_energy >= STAT_MOD_MAJOR_COST:
        return STAT_MOD_MAJOR_VALUE, STAT_MOD_MAJOR_COST
    if leftover_energy >= STAT_MOD_MINOR_COST:
        return STAT_MOD_MINOR_VALUE, STAT_MOD_MINOR_COST
    return None


def apply_stat_mod(base: StatBlock, stat: str, major: bool) -> StatBlock:
    """Add one stat mod's value to `stat`. Caller is responsible for energy fit
    (best_affordable_mod) — this is just the math."""
    return base.with_delta(stat, stat_mod_value(major))


def apply_tuning_trade(base: StatBlock, plus_stat: str, minus_stat: str) -> StatBlock:
    """Tier-5 tuning: move TUNING_TRADE points from `minus_stat` to `plus_stat`."""
    if plus_stat == minus_stat:
        return base
    return base.with_delta(plus_stat, TUNING_TRADE).with_delta(minus_stat, -TUNING_TRADE)


def apply_balanced_tuning(base: StatBlock) -> StatBlock:
    """Balanced tuning (available at every tier): +TUNING_BALANCED to all six stats."""
    return StatBlock(tuple(v + TUNING_BALANCED for v in base.values))  # type: ignore[arg-type]


def has_tuning_trade(gear_tier: int) -> bool:
    """True if a piece of this gear tier (1–5) has the point-moving tuning socket."""
    return gear_tier >= TUNING_TRADE_MIN_TIER


# ── Base derivation ───────────────────────────────────────────────────────────


def strip_to_base(
    live_stats: StatBlock, equipped_mod: StatBlock, equipped_tuning: StatBlock
) -> StatBlock:
    """Recover a piece's fixed base (archetype roll + masterwork) by subtracting the
    swappable plugs the optimizer is free to change — the currently equipped stat mod
    and tuning — off the live stats. Masterwork is already folded into `live_stats`,
    so we never recompute it; subtraction is exact regardless of tier or plug."""
    return live_stats - equipped_mod - equipped_tuning
