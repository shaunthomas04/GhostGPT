"""Destiny 2 manifest service.

Downloads the English DestinyInventoryItemDefinition table once per manifest
version, strips it to the fields GhostGPT needs, and caches the result on disk
(~10-20 MB instead of the full ~150-200 MB table). Item *and* plug/perk names
both resolve from this one table.

Part of the service layer: nothing outside this module fetches manifest content.
"""

import asyncio
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from ghostgpt.build_engine.stat_calculator import STAT_HASHES

# The six Armor 3.0 stat hashes — used to keep only armor-stat investment values when
# stripping the manifest, so the build engine can read a plug's stat contribution.
_ARMOR_STAT_HASHES: frozenset[int] = frozenset(STAT_HASHES.values())

PLATFORM_URL = "https://www.bungie.net/Platform"
CONTENT_URL = "https://www.bungie.net"

ITEM_TYPE_ARMOR = 2
ITEM_TYPE_WEAPON = 3
ACTIVITY_MODE_RAID = 4       # DestinyActivityModeType.Raid
ACTIVITY_MODE_DUNGEON = 82   # DestinyActivityModeType.Dungeon
TIER_TYPE_EXOTIC = 6
TIER_NAMES = {2: "Common", 3: "Rare", 4: "Legendary", 5: "Legendary", 6: "Exotic"}

CLASS_TYPE_NAMES = {0: "titan", 1: "hunter", 2: "warlock", 3: "any"}

# The three weapon equipment buckets. Real, equippable weapons live in these; the
# manifest also carries dummy/display "weapons" (quest icons, holiday oven fuel, ...)
# in other buckets, so filtering by bucket keeps them out of weapon-name lookups.
WEAPON_BUCKETS: frozenset[int] = frozenset({
    1498876634,  # Kinetic
    2465295065,  # Energy
    953998645,   # Power
})


@dataclass(slots=True)
class ItemDef:
    name: str
    item_type: int
    item_type_name: str
    tier_type: int
    class_type: int
    bucket_hash: int
    # Armor-stat contribution of this item/plug ({stat hash: value}) and its energy
    # cost — needed by the build engine to strip a piece's socketed stat mod/tuning back
    # to its base and to fit new mods. Empty/0 for items without stat plugs.
    investment_stats: dict[int, int] = field(default_factory=dict)
    energy_cost: int = 0
    # Row order in Bungie's definition table. New definitions are appended, so among
    # same-named weapon reissues the highest index is the newest version (verified
    # live 2026-07-04: Fatebringer old/new = 23463/33334).
    index: int = 0


class ManifestService:
    def __init__(self, api_key: str, cache_dir: Path) -> None:
        self._api_key = api_key
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._version: str = ""
        self._items: dict[int, ItemDef] = {}
        self._activities: dict[int, str] = {}      # hash -> activity name (scouting)
        self._raids: dict[str, set[int]] = {}       # raid name -> its activity hashes
        self._dungeons: dict[str, set[int]] = {}    # dungeon name -> its activity hashes
        self._grandmasters: dict[str, set[int]] = {}  # GM strike/conquest name -> hashes
        self._gm_conquests: set[int] = set()  # current-era (Conquest) subset of GM hashes
        self._modifiers: dict[int, tuple[str, str]] = {}  # modifier hash -> (name, desc)
        # Armor sets (Edge of Fate set-bonus system): set hash -> display name, the
        # inverted item hash -> set hash membership index, and each set's bonus perks
        # as (required piece count, perk name, perk description).
        self._set_names: dict[int, str] = {}
        self._item_sets: dict[int, int] = {}
        self._set_perks: dict[int, tuple[tuple[int, str, str], ...]] = {}
        # Weapon display name -> manifest hashes, built lazily from the item table
        # (a name can span several hashes: reissues, seasonal reprints).
        self._weapon_index: dict[str, tuple[int, ...]] = {}

    async def load(self) -> None:
        async with httpx.AsyncClient(
            headers={"X-API-Key": self._api_key},
            timeout=httpx.Timeout(600.0, connect=30.0),
        ) as client:
            meta = (await self._get_json(client, f"{PLATFORM_URL}/Destiny2/Manifest/"))["Response"]
            self._version = meta["version"]
            paths = meta["jsonWorldComponentContentPaths"]["en"]
            # These four loads are independent of each other (each reads its own cache
            # file / fetches its own path), so run them concurrently instead of
            # sequentially awaiting each — on a cold start with no manifest seed, the
            # three small tables download alongside the large item table instead of
            # after it.
            (
                self._items,
                (
                    self._activities, self._raids, self._dungeons, self._grandmasters,
                    self._gm_conquests,
                ),
                self._modifiers,
                (self._set_names, self._item_sets, self._set_perks),
            ) = await asyncio.gather(
                self._load_items(client, paths["DestinyInventoryItemDefinition"]),
                self._load_activity_defs(client, paths.get("DestinyActivityDefinition")),
                self._load_modifier_defs(client, paths.get("DestinyActivityModifierDefinition")),
                self._load_item_sets(
                    client,
                    paths.get("DestinyEquipableItemSetDefinition"),
                    paths.get("DestinySandboxPerkDefinition"),
                ),
            )

    async def _load_items(self, client: httpx.AsyncClient, item_path: str) -> dict[int, ItemDef]:
        # `items3-` cache carries armor-stat investment + energy cost (for the build
        # engine) and the definition-table row index (newest-reissue detection for
        # god-roll links); older `items-`/`items2-` caches lacked fields, so each is
        # a distinct file/version.
        cache_file = self._cache_dir / f"items3-{self._version}.json"
        if cache_file.exists():
            raw: dict[str, list[Any]] = json.loads(cache_file.read_text())
        else:
            print("Downloading Destiny item manifest (one-time per game update, ~150 MB)...")
            full = await self._get_json(client, CONTENT_URL + item_path)
            raw = _strip_items(full)
            for old in self._cache_dir.glob("items*.json"):
                old.unlink()
            cache_file.write_text(json.dumps(raw))
            print(f"Manifest cached ({len(raw)} items).")
        return {
            int(h): ItemDef(
                name=f[0],
                item_type=f[1],
                item_type_name=f[2],
                tier_type=f[3],
                class_type=f[4],
                bucket_hash=f[5],
                investment_stats={int(k): v for k, v in (f[6] if len(f) > 6 else {}).items()},
                energy_cost=f[7] if len(f) > 7 else 0,
                index=f[8] if len(f) > 8 else 0,
            )
            for h, f in raw.items()
        }

    async def _load_activity_defs(
        self, client: httpx.AsyncClient, path: str | None
    ) -> tuple[
        dict[int, str], dict[str, set[int]], dict[str, set[int]], dict[str, set[int]],
        set[int],
    ]:
        """Load DestinyActivityDefinition down to hash -> [name, is_raid, is_dungeon],
        cached on disk. Returns (hash -> name) for general lookups plus raid, dungeon,
        and Grandmaster family maps (name -> hashes) for clear reporting, and the
        current-era (Conquest) subset of the GM hashes so reports can split legacy vs
        current play. One activity (e.g. "King's Fall") spans several hashes
        (normal/master/legacy), so they're grouped by cleaned display name."""
        if not path:
            return {}, {}, {}, {}, set()
        cache_file = self._cache_dir / f"activitymodes4-{self._version}.json"
        if cache_file.exists():
            raw: dict[str, list[Any]] = json.loads(cache_file.read_text())
        else:
            full = await self._get_json(client, CONTENT_URL + path)
            raw = {}
            for h, d in full.items():
                name = d.get("displayProperties", {}).get("name", "")
                if not name:
                    continue
                modes = set(d.get("activityModeTypes") or [])
                direct = d.get("directActivityModeType")
                if direct is not None:
                    modes.add(direct)
                raw[h] = [
                    name,
                    1 if ACTIVITY_MODE_RAID in modes else 0,
                    1 if ACTIVITY_MODE_DUNGEON in modes else 0,
                ]
            for old in self._cache_dir.glob("activitymodes*-*.json"):
                old.unlink()
            cache_file.write_text(json.dumps(raw))

        return (*_group_activities(raw), _gm_conquest_hashes(raw))

    async def _load_modifier_defs(
        self, client: httpx.AsyncClient, path: str | None
    ) -> dict[int, tuple[str, str]]:
        """Load DestinyActivityModifierDefinition down to hash -> (name, description),
        cached on disk — how the weekly report names an activity's live modifiers
        (Surges, Threats, Overcharged weapons, Champions, Banes). Unnamed modifiers
        (internal plumbing) are dropped at cache-build time."""
        if not path:
            return {}
        cache_file = self._cache_dir / f"modifierdefs-{self._version}.json"
        if cache_file.exists():
            raw: dict[str, list[str]] = json.loads(cache_file.read_text())
        else:
            full = await self._get_json(client, CONTENT_URL + path)
            raw = {}
            for h, d in full.items():
                dp = d.get("displayProperties", {})
                name = dp.get("name", "")
                if not name:
                    continue
                raw[h] = [name, dp.get("description", "")]
            for old in self._cache_dir.glob("modifierdefs-*.json"):
                old.unlink()
            cache_file.write_text(json.dumps(raw))
        return {int(h): (entry[0], entry[1]) for h, entry in raw.items()}

    async def _load_item_sets(
        self, client: httpx.AsyncClient, path: str | None, perks_path: str | None
    ) -> tuple[dict[int, str], dict[int, int], dict[int, tuple[tuple[int, str, str], ...]]]:
        """Load DestinyEquipableItemSetDefinition (the Edge-of-Fate armor sets with
        2-piece/4-piece bonuses) down to {set hash: name}, the inverted
        {item hash: set hash} membership index, and each set's bonus perks resolved to
        (required count, perk name, perk description) via DestinySandboxPerkDefinition
        — all cached on disk in one tiny file (~56 sets). The perk table is only
        fetched while building the cache; the resolved strings are what's stored."""
        if not path:
            return {}, {}, {}
        # equipsets2-: the original equipsets- cache lacked the resolved perk text.
        cache_file = self._cache_dir / f"equipsets2-{self._version}.json"
        if cache_file.exists():
            raw: dict[str, list[Any]] = json.loads(cache_file.read_text())
        else:
            full = await self._get_json(client, CONTENT_URL + path)
            perk_defs: dict[str, Any] = {}
            if perks_path:
                perk_defs = await self._get_json(client, CONTENT_URL + perks_path)

            def perk_text(perk_hash: int) -> tuple[str, str]:
                dp = perk_defs.get(str(perk_hash), {}).get("displayProperties", {})
                return dp.get("name", ""), dp.get("description", "")

            raw = {}
            for h, d in full.items():
                name = d.get("displayProperties", {}).get("name", "")
                if not name:
                    continue
                perks = [
                    [p.get("requiredSetCount", 0), *perk_text(p.get("sandboxPerkHash", 0))]
                    for p in d.get("setPerks", [])
                ]
                raw[h] = [name, d.get("setItems", []), perks]
            for old in self._cache_dir.glob("equipsets*-*.json"):
                old.unlink()
            cache_file.write_text(json.dumps(raw))

        set_names = {int(h): entry[0] for h, entry in raw.items()}
        item_sets = {
            int(item_hash): int(h) for h, entry in raw.items() for item_hash in entry[1]
        }
        set_perks = {
            int(h): tuple(
                (int(count), str(name), str(desc))
                for count, name, desc in (entry[2] if len(entry) > 2 else [])
            )
            for h, entry in raw.items()
        }
        return set_names, item_sets, set_perks

    @staticmethod
    async def _get_json(client: httpx.AsyncClient, url: str) -> Any:
        r = await client.get(url)
        r.raise_for_status()
        return r.json()

    # ── Lookups ───────────────────────────────────────────────────────────────

    def item(self, item_hash: int) -> ItemDef | None:
        return self._items.get(item_hash)

    def item_name(self, item_hash: int) -> str:
        d = self._items.get(item_hash)
        return d.name if d else f"[{item_hash}]"

    def item_set(self, item_hash: int) -> int | None:
        """The armor set this item belongs to (Edge-of-Fate set bonuses), or None."""
        return self._item_sets.get(item_hash)

    def set_name(self, set_hash: int) -> str:
        return self._set_names.get(set_hash, f"[{set_hash}]")

    def set_perks(self, set_hash: int) -> tuple[tuple[int, str, str], ...]:
        """A set's bonus perks as (required piece count, perk name, description),
        e.g. ((2, "Terminal Velocity", "Final blows..."), (4, "Power Loader", ...))."""
        return self._set_perks.get(set_hash, ())

    def weapon_index(self) -> dict[str, tuple[int, ...]]:
        """Every real weapon's display name -> its manifest hashes (sorted). Covers
        ALL weapons in the game, not just what the Guardian owns — used to resolve a
        possibly-mistyped weapon name for god-roll lookups. Only items in the three
        weapon equipment buckets count, which excludes the manifest's dummy/display
        copies. Built once per session, lazily, from the loaded item table."""
        if not self._weapon_index and self._items:
            by_name: dict[str, list[int]] = {}
            for item_hash, d in self._items.items():
                if d.item_type == ITEM_TYPE_WEAPON and d.bucket_hash in WEAPON_BUCKETS:
                    by_name.setdefault(d.name, []).append(item_hash)
            self._weapon_index = {
                name: tuple(sorted(hashes)) for name, hashes in by_name.items()
            }
        return self._weapon_index

    def activity_name(self, activity_hash: int) -> str:
        return self._activities.get(activity_hash, f"[{activity_hash}]")

    def find_activities(self, term: str) -> list[tuple[int, str]]:
        """Activity (hash, name) pairs whose name contains `term`, case-insensitive.
        One activity (e.g. "King's Fall") spans several hashes — normal, master,
        legacy — so callers sum completions across all of them."""
        needle = term.strip().casefold()
        if not needle:
            return []
        return [(h, name) for h, name in self._activities.items() if needle in name.casefold()]

    def raid_groups(self) -> dict[str, set[int]]:
        """Raid name -> every activity hash for that raid (all versions). Used to
        total a player's clears per raid for a raid.report-style breakdown."""
        return self._raids

    def dungeon_groups(self) -> dict[str, set[int]]:
        """Dungeon name -> every activity hash for that dungeon (all versions)."""
        return self._dungeons

    def grandmaster_groups(self) -> dict[str, set[int]]:
        """Grandmaster-and-above strike/conquest name -> its activity hashes. Covers
        legacy GM Nightfalls (Ordeal and named eras), the GM Conquests that replaced
        them (Edge of Fate), and Ultimate Conquests (the tier above GM, folded into
        the GM record), so a player's GM clears total across every era and tier."""
        return self._grandmasters

    def modifier_display(self, modifier_hash: int) -> tuple[str, str]:
        """A modifier's (name, description); ("", "") when unnamed/unknown."""
        return self._modifiers.get(modifier_hash, ("", ""))

    def gm_conquest_hashes(self) -> set[int]:
        """The current-era subset of the GM hashes: GM & Ultimate Conquests (the
        Portal system). Any GM hash not in here is legacy (pre–Edge of Fate), which
        is how the Nightfall report splits a player's clears by era."""
        return self._gm_conquests


def _gm_conquest_hashes(raw: dict[str, list[Any]]) -> set[int]:
    """The current-era GM hashes: GM & Ultimate Conquests. Everything else in the
    grandmaster groups is a legacy (pre–Edge of Fate) GM Nightfall."""
    return {
        int(h) for h, (name, *_rest) in raw.items()
        if _is_grandmaster_nightfall(name) and "conquest" in name.casefold()
    }


def _clean_activity_family_name(name: str) -> str:
    """Collapse an activity's difficulty variants to one family name, so a player's
    clears of all versions total together: "Vault of Glass: Master" and "Vault of
    Glass: Standard" both become "Vault of Glass". Applies to raids and dungeons."""
    base = name.split(":")[0]
    base = re.sub(r"\s*\(.*\)\s*$", "", base)  # drop a trailing "(Master)" etc.
    return base.strip()


def _is_grandmaster_nightfall(name: str) -> bool:
    """True for the GM-and-above lineage across all eras: The Ordeal GMs
    ("The Ordeal: Grandmaster: Broodhold"), the named GM Nightfalls ("Nightfall
    Grandmaster: The Corrupted"), the GM Conquests that replaced them
    ("Grandmaster Conquest: Arms Dealer: Customize"), and Ultimate Conquests — the
    Portal tier ABOVE Grandmaster, folded into the GM record (product decision
    2026-07-07). Requires "grandmaster" plus a strike context
    ("nightfall"/"conquest"/"ordeal") so unrelated GM activities (e.g.
    "Excision: Grandmaster") are excluded."""
    low = name.casefold()
    if "ultimate conquest" in low:
        return True
    return "grandmaster" in low and (
        "nightfall" in low or "conquest" in low or "ordeal" in low
    )


# Era wrappers that precede the strike name in a GM activity's title, stripped
# iteratively by _clean_gm_name: "The Ordeal: Grandmaster: Broodhold" → "Broodhold".
# Strike names never start with these words, so stripping can't eat a real name.
_GM_PREFIXES: frozenset[str] = frozenset({
    "nightfall", "nightfall grandmaster", "grandmaster", "grandmaster conquest",
    "ultimate conquest", "the ordeal",
})

# What's left of a rotating GM's name once the era wrappers are stripped — these carry
# no strike name at all ("Nightfall: Grandmaster", "Nightfall: The Ordeal: Grandmaster",
# a bare "Nightfall Grandmaster"), so they all pool into one "Grandmaster Nightfall"
# family.
_GM_GENERIC: frozenset[str] = frozenset({"grandmaster", "nightfall grandmaster", "nightfall"})


def _clean_gm_name(name: str) -> str:
    """Reduce a GM activity name to its strike/conquest, so every era of the same
    activity groups together: "The Ordeal: Grandmaster: Broodhold" and "Nightfall
    Grandmaster: Broodhold" both become "Broodhold" (verified against the live
    manifest 2026-07-07). Rotating GMs with no strike in the name become
    "Grandmaster Nightfall"."""
    base = re.sub(r"\s*:\s*customize\s*$", "", name, flags=re.IGNORECASE)  # drop ": Customize"
    parts = [p.strip() for p in base.split(":")]
    while len(parts) > 1 and parts[0].casefold() in _GM_PREFIXES:
        parts.pop(0)
    strike = ": ".join(parts).strip()
    if strike.casefold() in _GM_GENERIC:
        return "Grandmaster Nightfall"
    return strike or name.strip()


# Bungie's manifest doesn't set the raid/dungeon mode on some newer content (Vesper's
# Host, Sundered Doctrine, The Desert Perpetual, ...), so mode detection alone misses
# them entirely — unlike Crota's End, none of their versions carry any raid/dungeon
# tag. These curated family-name sets are a reliable supplement: a family named here
# is treated as that kind even when its activityModeTypes omit it. Add new raids and
# dungeons as they ship.
_KNOWN_RAIDS: frozenset[str] = frozenset({
    "The Desert Perpetual",  # Edge of Fate raid — no mode tag (verified 2026-07-07)
})

_KNOWN_DUNGEONS: frozenset[str] = frozenset({
    "The Shattered Throne",
    "Pit of Heresy",
    "Prophecy",
    "Grasp of Avarice",
    "Duality",
    "Spire of the Watcher",
    "Ghosts of the Deep",
    "Warlord's Ruin",
    "Vesper's Host",
    "Sundered Doctrine",
})


def _group_activities(
    raw: dict[str, list[Any]],
) -> tuple[dict[int, str], dict[str, set[int]], dict[str, set[int]], dict[str, set[int]]]:
    """Turn raw `hash -> [name, is_raid, is_dungeon]` into the lookup maps used for clear
    reporting: every hash's name, plus raid / dungeon / Grandmaster family maps
    (name -> hashes).

    A family's raid-vs-dungeon kind is decided ONCE for all its versions, not per hash.
    Bungie's manifest mis-tags some versions of a few activities — Crota's End
    "Normal"/"Legend" carry the dungeon mode instead of raid — which, grouped per hash,
    would split one activity across both maps and drop the clears earned on the mis-tagged
    version. Any raid tag wins (mode 4 is never set on a real dungeon), so every version
    of a mis-tagged raid is still counted as that raid. Newer dungeons carry no mode tag
    at all, so `_KNOWN_DUNGEONS` supplements detection for those by family name."""
    names: dict[int, str] = {}
    grandmasters: dict[str, set[int]] = {}
    families: dict[str, dict[str, Any]] = {}
    for h, (name, is_raid, is_dungeon) in raw.items():
        activity_hash = int(h)
        names[activity_hash] = name
        # Grandmaster endgame: legacy GM Nightfalls AND the current GM Conquests that
        # replaced them in The Edge of Fate (both carry "Grandmaster"). Detected by name,
        # so the live manifest keeps this current as content rotates.
        if _is_grandmaster_nightfall(name):
            grandmasters.setdefault(_clean_gm_name(name), set()).add(activity_hash)
        family = _clean_activity_family_name(name)
        known_raid = family in _KNOWN_RAIDS
        known_dungeon = family in _KNOWN_DUNGEONS
        if not (is_raid or is_dungeon or known_raid or known_dungeon):
            continue
        fam = families.setdefault(family, {"hashes": set(), "raid": False, "dungeon": False})
        fam["hashes"].add(activity_hash)
        if is_raid or known_raid:
            fam["raid"] = True
        if is_dungeon or known_dungeon:
            fam["dungeon"] = True

    # GM Conquest names shorten their strike's Nightfall-era name two ways (verified
    # against the live manifest 2026-07-07): the leading "The " is dropped ("Arms
    # Dealer" vs "The Arms Dealer") and a "Battleground" infix is dropped ("Heist
    # Mars" vs "Heist Battleground: Mars"). Merge each pair under the legacy name so
    # one strike's clears total across eras.
    for short in [n for n in grandmasters if f"The {n}" in grandmasters]:
        grandmasters[f"The {short}"] |= grandmasters.pop(short)
    for long in [n for n in grandmasters if " Battleground:" in n]:
        short = long.replace(" Battleground:", "")
        if short in grandmasters:
            grandmasters[long] |= grandmasters.pop(short)

    raids: dict[str, set[int]] = {}
    dungeons: dict[str, set[int]] = {}
    for family, fam in families.items():
        if fam["raid"]:
            raids[family] = fam["hashes"]
        elif fam["dungeon"]:
            dungeons[family] = fam["hashes"]
    return names, raids, dungeons, grandmasters


def _strip_items(full: dict[str, dict[str, Any]]) -> dict[str, list[Any]]:
    """Keep only the named items and only the fields GhostGPT uses."""
    out: dict[str, list[Any]] = {}
    for h, d in full.items():
        name = d.get("displayProperties", {}).get("name", "")
        if not name:
            continue
        inventory = d.get("inventory", {})
        # Armor-stat investment (e.g. a stat mod's +10 health, a tuning trade's ±5) keyed
        # by stat hash, so the build engine can strip a piece back to its base roll.
        investment: dict[str, int] = {}
        for stat in d.get("investmentStats", []) or []:
            stat_hash = stat.get("statTypeHash")
            if stat_hash in _ARMOR_STAT_HASHES:
                investment[str(stat_hash)] = investment.get(str(stat_hash), 0) + int(
                    stat.get("value", 0)
                )
        energy_cost = (d.get("plug", {}) or {}).get("energyCost", {}).get("energyCost", 0)
        out[h] = [
            name,
            d.get("itemType", 0),
            d.get("itemTypeDisplayName", ""),
            inventory.get("tierType", 0),
            d.get("classType", 3),
            inventory.get("bucketTypeHash", 0),
            investment,
            energy_cost,
            d.get("index", 0),
        ]
    return out
