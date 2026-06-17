"""Destiny 2 manifest service.

Downloads the English DestinyInventoryItemDefinition table once per manifest
version, strips it to the fields GhostGPT needs, and caches the result on disk
(~10-20 MB instead of the full ~150-200 MB table). Item *and* plug/perk names
both resolve from this one table.

Part of the service layer: nothing outside this module fetches manifest content.
"""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

PLATFORM_URL = "https://www.bungie.net/Platform"
CONTENT_URL = "https://www.bungie.net"

ITEM_TYPE_ARMOR = 2
ITEM_TYPE_WEAPON = 3
TIER_TYPE_EXOTIC = 6
TIER_NAMES = {2: "Common", 3: "Rare", 4: "Legendary", 5: "Legendary", 6: "Exotic"}

CLASS_TYPE_NAMES = {0: "titan", 1: "hunter", 2: "warlock", 3: "any"}


@dataclass(slots=True)
class ItemDef:
    name: str
    item_type: int
    item_type_name: str
    tier_type: int
    class_type: int
    bucket_hash: int


class ManifestService:
    def __init__(self, api_key: str, cache_dir: Path) -> None:
        self._api_key = api_key
        self._cache_dir = cache_dir
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._version: str = ""
        self._items: dict[int, ItemDef] = {}
        self._milestones: dict[int, tuple[str, str]] = {}  # hash -> (name, description)
        self._modifiers: dict[int, tuple[str, str]] = {}   # hash -> (name, description)

    async def load(self) -> None:
        async with httpx.AsyncClient(
            headers={"X-API-Key": self._api_key},
            timeout=httpx.Timeout(600.0, connect=30.0),
        ) as client:
            meta = (await self._get_json(client, f"{PLATFORM_URL}/Destiny2/Manifest/"))["Response"]
            self._version = meta["version"]
            paths = meta["jsonWorldComponentContentPaths"]["en"]
            self._items = await self._load_items(client, paths["DestinyInventoryItemDefinition"])
            self._milestones = await self._load_names(
                client, paths.get("DestinyMilestoneDefinition"), "milestones"
            )
            self._modifiers = await self._load_names(
                client, paths.get("DestinyActivityModifierDefinition"), "modifiers"
            )

    async def _load_items(self, client: httpx.AsyncClient, item_path: str) -> dict[int, ItemDef]:
        cache_file = self._cache_dir / f"items-{self._version}.json"
        if cache_file.exists():
            raw: dict[str, list[Any]] = json.loads(cache_file.read_text())
        else:
            print("Downloading Destiny item manifest (one-time per game update, ~150 MB)...")
            full = await self._get_json(client, CONTENT_URL + item_path)
            raw = _strip_items(full)
            for old in self._cache_dir.glob("items-*.json"):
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
            )
            for h, f in raw.items()
        }

    async def _load_names(
        self, client: httpx.AsyncClient, path: str | None, label: str
    ) -> dict[int, tuple[str, str]]:
        """Load a definition table down to (name, description) per hash, cached."""
        if not path:
            return {}
        cache_file = self._cache_dir / f"{label}-{self._version}.json"
        if cache_file.exists():
            raw: dict[str, list[str]] = json.loads(cache_file.read_text())
        else:
            full = await self._get_json(client, CONTENT_URL + path)
            raw = {
                h: [
                    d.get("displayProperties", {}).get("name", ""),
                    d.get("displayProperties", {}).get("description", ""),
                ]
                for h, d in full.items()
            }
            for old in self._cache_dir.glob(f"{label}-*.json"):
                old.unlink()
            cache_file.write_text(json.dumps(raw))
        return {int(h): (v[0], v[1]) for h, v in raw.items()}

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

    def milestone_name(self, milestone_hash: int) -> str:
        entry = self._milestones.get(milestone_hash)
        return entry[0] if entry and entry[0] else f"[{milestone_hash}]"

    def modifier(self, modifier_hash: int) -> tuple[str, str] | None:
        """(name, description) for an activity modifier, or None."""
        return self._modifiers.get(modifier_hash)


def _strip_items(full: dict[str, dict[str, Any]]) -> dict[str, list[Any]]:
    """Keep only the named items and only the fields GhostGPT uses."""
    out: dict[str, list[Any]] = {}
    for h, d in full.items():
        name = d.get("displayProperties", {}).get("name", "")
        if not name:
            continue
        inventory = d.get("inventory", {})
        out[h] = [
            name,
            d.get("itemType", 0),
            d.get("itemTypeDisplayName", ""),
            inventory.get("tierType", 0),
            d.get("classType", 3),
            inventory.get("bucketTypeHash", 0),
        ]
    return out
