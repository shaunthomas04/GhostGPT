"""Typed data contracts for the build engine. The LLM produces a BuildRequest;
the engine consumes it and produces BuildResults. Nothing here touches an LLM
or the Bungie API.

Stat model: Armor 3.0 — weapons, health, class, grenade, super, melee (0-200)."""

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ArmorSlot(str, Enum):
    HELMET = "helmet"
    GAUNTLETS = "gauntlets"
    CHEST = "chest"
    LEGS = "legs"
    CLASS_ITEM = "class_item"


class ArmorPiece(BaseModel):
    instance_id: str
    item_hash: int
    name: str
    slot: ArmorSlot
    class_type: str  # "titan" | "hunter" | "warlock" | "any"
    is_exotic: bool = False
    is_masterworked: bool = False
    archetype: str | None = None  # e.g. "Bulwark" — informational
    gear_tier: int = 0  # 1-5; 0 = unknown/legacy. Tier 5 grants a tuning socket.
    energy_capacity: int = 10  # 11 on Tier 4/5 gear
    # Intrinsic stats as they currently are on the item (masterwork included,
    # removable mods excluded).
    stats: dict[str, int] = Field(default_factory=dict)
    location: str = "vault"  # "vault" or a character_id


class ModAssignment(BaseModel):
    stat: str
    bonus: int  # +10 major, +5 minor, +5 tuning
    kind: str  # "major" | "minor" | "tuning"
    piece_instance_id: str
    from_stat: str | None = None  # tuning only: donor stat losing `bonus` points


class BuildRequest(BaseModel):
    """Schema defined in CLAUDE.md. The LLM fills this in; the engine consumes it."""

    activity_type: str = Field(description='e.g. "grandmaster", "raid", "pvp", "general"')
    character_class: str = Field(description='"titan" | "hunter" | "warlock"')
    subclass: str | None = Field(default=None, description='e.g. "arc", "void", "solar"')
    preferred_exotic: str | None = Field(
        default=None, description='Exotic armor name, e.g. "Heart of Inmost Light"'
    )
    preferred_weapons: list[str] = Field(default_factory=list)
    stat_priorities: list[str] = Field(
        default_factory=list,
        description='Ordered stat names, e.g. ["health", "grenade"]',
    )
    constraints: dict[str, Any] = Field(
        default_factory=dict,
        description='Stat floors/ceilings (0-200), e.g. {"min_health": 100}',
    )


class BuildResult(BaseModel):
    pieces: list[ArmorPiece]
    mods: list[ModAssignment]
    final_stats: dict[str, int]
    total_stats: int
    score: float
