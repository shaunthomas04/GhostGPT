"""Translate raw Bungie profile responses into typed ArmorPiece models for the
build engine. Pure parsing — no I/O.

Armor 3.0 notes:
- The six stat definitions kept their pre-Edge-of-Fate hashes; only the names
  changed (Mobility→Weapons, Resilience→Health, Recovery→Class,
  Discipline→Grenade, Intellect→Super, Strength→Melee).
- Live item stats (component 304) include masterwork and socketed mods. We
  subtract removable stat/tuning mods (detected by plug name) to recover the
  item's intrinsic stats; masterwork bonuses stay baked in, matching the
  engine's stat model.
- A swap-tuning mod's donor stat can't be recovered from plug names alone, so
  intrinsic stats for tuned pieces may be off by 5 on one stat — acceptable
  noise for ranking.
"""

from typing import Any

from ghostgpt.build_engine.models import ArmorPiece, ArmorSlot
from ghostgpt.build_engine.stat_calculator import ARCHETYPES, STAT_NAMES, TUNING_BONUS
from ghostgpt.manifest import CLASS_TYPE_NAMES, ITEM_TYPE_ARMOR, TIER_TYPE_EXOTIC, ManifestService

STAT_HASHES: dict[int, str] = {
    2996146975: "weapons",  # formerly Mobility
    392767087: "health",  # formerly Resilience
    1943323491: "class",  # formerly Recovery
    1735777505: "grenade",  # formerly Discipline
    144602215: "super",  # formerly Intellect
    4244567218: "melee",  # formerly Strength
}

BUCKET_TO_SLOT: dict[int, ArmorSlot] = {
    3448274439: ArmorSlot.HELMET,
    3551918588: ArmorSlot.GAUNTLETS,
    14239492: ArmorSlot.CHEST,
    20886954: ArmorSlot.LEGS,
    1585787867: ArmorSlot.CLASS_ITEM,
}


def _equipped_mod_bonuses(
    plug_hashes: list[int], manifest: ManifestService
) -> dict[str, int]:
    """Stat bonuses granted by currently socketed removable mods, by plug name."""
    bonuses = {stat: 0 for stat in STAT_NAMES}
    for plug_hash in plug_hashes:
        plug = manifest.item(plug_hash)
        if plug is None:
            continue
        name = plug.name.casefold()
        for stat in STAT_NAMES:
            if name == f"{stat} mod":
                bonuses[stat] += 10
            elif name == f"minor {stat} mod":
                bonuses[stat] += 5
            elif name.startswith(f"{stat} tuning"):
                bonuses[stat] += TUNING_BONUS  # donor stat unknown — see module docstring
    return bonuses


def _derive_archetype(intrinsic: dict[str, int]) -> str | None:
    """Best-effort archetype from the two highest intrinsic stats."""
    rolled = sorted(
        (s for s in STAT_NAMES if intrinsic.get(s, 0) > 0),
        key=lambda s: -intrinsic[s],
    )
    if len(rolled) < 2:
        return None
    top_two = {rolled[0], rolled[1]}
    for name, (primary, secondary) in ARCHETYPES.items():
        if {primary, secondary} == top_two:
            return name
    return None


def parse_armor(profile: dict[str, Any], manifest: ManifestService) -> list[ArmorPiece]:
    """Extract every armor piece (characters + vault) from a full profile response."""
    instances = profile.get("itemComponents", {}).get("instances", {}).get("data", {})
    stats_data = profile.get("itemComponents", {}).get("stats", {}).get("data", {})
    sockets_data = profile.get("itemComponents", {}).get("sockets", {}).get("data", {})

    raw_items: list[tuple[dict[str, Any], str]] = []
    for item in profile.get("profileInventory", {}).get("data", {}).get("items", []):
        raw_items.append((item, "vault"))
    for char_id, inv in profile.get("characterInventories", {}).get("data", {}).items():
        raw_items.extend((item, char_id) for item in inv.get("items", []))
    for char_id, inv in profile.get("characterEquipment", {}).get("data", {}).items():
        raw_items.extend((item, char_id) for item in inv.get("items", []))

    pieces: list[ArmorPiece] = []
    for item, location in raw_items:
        instance_id = item.get("itemInstanceId")
        if not instance_id:
            continue
        definition = manifest.item(item["itemHash"])
        if definition is None or definition.item_type != ITEM_TYPE_ARMOR:
            continue
        slot = BUCKET_TO_SLOT.get(definition.bucket_hash)
        if slot is None:
            continue

        instance = instances.get(instance_id, {})
        energy = instance.get("energy", {}).get("energyCapacity", 10)
        gear_tier = int(instance.get("gearTier", 0) or 0)

        live_stats = stats_data.get(instance_id, {}).get("stats", {})
        displayed = {
            STAT_HASHES[int(h)]: s.get("value", 0)
            for h, s in live_stats.items()
            if int(h) in STAT_HASHES
        }

        plug_hashes = [
            s["plugHash"]
            for s in sockets_data.get(instance_id, {}).get("sockets", [])
            if s.get("plugHash")
        ]
        mod_bonuses = _equipped_mod_bonuses(plug_hashes, manifest)

        intrinsic = {
            stat: max(displayed.get(stat, 0) - mod_bonuses[stat], 0) for stat in STAT_NAMES
        }
        # Fresh armor rolls exactly three stats; masterworking fills the other
        # three with +5 each. All six stats present => masterworked.
        is_masterworked = all(intrinsic[stat] > 0 for stat in STAT_NAMES)

        pieces.append(
            ArmorPiece(
                instance_id=instance_id,
                item_hash=item["itemHash"],
                name=definition.name,
                slot=slot,
                class_type=CLASS_TYPE_NAMES.get(definition.class_type, "any"),
                is_exotic=definition.tier_type == TIER_TYPE_EXOTIC,
                is_masterworked=is_masterworked,
                archetype=_derive_archetype(intrinsic),
                gear_tier=gear_tier,
                energy_capacity=energy,
                stats=intrinsic,
                location=location,
            )
        )
    return pieces
