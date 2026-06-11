"""Destiny 2 manifest service.

Downloads the English DestinyInventoryItemDefinition table once per manifest
version, strips it down to the fields GhostGPT needs, and caches the result on
disk (~10-20 MB instead of the full ~200 MB table). Also caches the small
stat-name and loadout-identifier tables.

This is part of the service layer: nothing outside this module fetches
manifest content.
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
    def __init__(self, api_key: str, cache_dir: Path | None = None) -> None:
        self._api_key = api_key
        self._cache_dir = cache_dir or Path.home() / ".ghostgpt" / "manifest"
        self._cache_dir.mkdir(parents=True, exist_ok=True)
        self._version: str = ""
        self._paths: dict[str, str] = {}
        self._items: dict[int, ItemDef] = {}
        self._stat_names: dict[int, str] = {}
        self._loadout_names: dict[int, str] = {}
        self._loadout_defaults: tuple[int, int, int] = (0, 0, 0)

    # ── Loading ───────────────────────────────────────────────────────────────

    async def load(self) -> None:
        async with httpx.AsyncClient(
            headers={"X-API-Key": self._api_key},
            timeout=httpx.Timeout(600.0, connect=30.0),
        ) as client:
            meta = (await self._get_json(client, f"{PLATFORM_URL}/Destiny2/Manifest/"))["Response"]
            self._version = meta["version"]
            self._paths = meta["jsonWorldComponentContentPaths"]["en"]

            self._items = await self._load_items(client)
            self._stat_names = {
                int(h): d.get("displayProperties", {}).get("name", "")
                for h, d in (await self._component(client, "DestinyStatDefinition")).items()
            }
            await self._load_loadout_tables(client)

    async def _load_items(self, client: httpx.AsyncClient) -> dict[int, ItemDef]:
        cache_file = self._cache_dir / f"items-v2-{self._version}.json"
        if cache_file.exists():
            raw: dict[str, list[Any]] = json.loads(cache_file.read_text())
        else:
            print("Downloading Destiny item manifest (one-time per game update, ~150 MB)...")
            full = await self._get_json(
                client, CONTENT_URL + self._paths["DestinyInventoryItemDefinition"]
            )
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

    async def _load_loadout_tables(self, client: httpx.AsyncClient) -> None:
        names = await self._component(client, "DestinyLoadoutNameDefinition")
        icons = await self._component(client, "DestinyLoadoutIconDefinition")
        colors = await self._component(client, "DestinyLoadoutColorDefinition")
        self._loadout_names = {
            int(h): d.get("displayProperties", {}).get("name", f"Loadout {h}")
            for h, d in names.items()
        }
        self._loadout_defaults = (
            min(int(h) for h in names),
            min(int(h) for h in icons),
            min(int(h) for h in colors),
        )

    async def _component(
        self, client: httpx.AsyncClient, name: str
    ) -> dict[str, dict[str, Any]]:
        cache_file = self._cache_dir / f"{name}-{self._version}.json"
        if cache_file.exists():
            data: dict[str, dict[str, Any]] = json.loads(cache_file.read_text())
            return data
        data = await self._get_json(client, CONTENT_URL + self._paths[name])
        for old in self._cache_dir.glob(f"{name}-*.json"):
            old.unlink()
        cache_file.write_text(json.dumps(data))
        return data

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

    def stat_name(self, stat_hash: int) -> str:
        return self._stat_names.get(stat_hash, f"[{stat_hash}]")

    def loadout_name(self, name_hash: int) -> str:
        return self._loadout_names.get(name_hash, "Unnamed")

    def loadout_default_identifiers(self) -> tuple[int, int, int]:
        """(name_hash, icon_hash, color_hash) usable for SnapshotLoadout."""
        return self._loadout_defaults


def _strip_items(full: dict[str, dict[str, Any]]) -> dict[str, list[Any]]:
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
