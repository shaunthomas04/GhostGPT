"""All Bungie Platform API I/O lives here (CLAUDE.md API isolation rule).

No route handler, agent node, or tool may call the Bungie API directly —
everything goes through BungieService. Every write operation is recorded via
the injected AuditLogger. The HTTP client is injectable for tests.
"""

from typing import Any

import httpx

from ghostgpt.audit import AuditLogger, NullAuditLogger

BASE_URL = "https://www.bungie.net/Platform"

CLASS_NAMES = {0: "Titan", 1: "Hunter", 2: "Warlock"}

# Profile components used by GhostGPT.
COMPONENT_PROFILE_INVENTORY = 102  # vault
COMPONENT_CHARACTERS = 200
COMPONENT_CHARACTER_INVENTORIES = 201
COMPONENT_CHARACTER_EQUIPMENT = 205
COMPONENT_CHARACTER_LOADOUTS = 206
COMPONENT_ITEM_INSTANCES = 300
COMPONENT_ITEM_STATS = 304
COMPONENT_ITEM_SOCKETS = 305

FULL_PROFILE_COMPONENTS = [
    COMPONENT_PROFILE_INVENTORY,
    COMPONENT_CHARACTERS,
    COMPONENT_CHARACTER_INVENTORIES,
    COMPONENT_CHARACTER_EQUIPMENT,
    COMPONENT_CHARACTER_LOADOUTS,
    COMPONENT_ITEM_INSTANCES,
    COMPONENT_ITEM_STATS,
    COMPONENT_ITEM_SOCKETS,
]


class BungieAPIError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class BungieService:
    def __init__(
        self,
        access_token: str,
        api_key: str,
        audit: AuditLogger | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._audit: AuditLogger = audit or NullAuditLogger()
        self._client = client or httpx.AsyncClient(
            base_url=BASE_URL,
            headers={
                "X-API-Key": api_key,
                "Authorization": f"Bearer {access_token}",
            },
            timeout=30.0,
        )

    async def __aenter__(self) -> "BungieService":
        return self

    async def __aexit__(self, *args: object) -> None:
        await self._client.aclose()

    # ── Internal helpers ──────────────────────────────────────────────────────

    async def _get(self, path: str, **params: Any) -> Any:
        r = await self._client.get(path, params=params or None)
        return self._unwrap(r)

    async def _post(self, path: str, body: dict[str, Any]) -> Any:
        r = await self._client.post(path, json=body)
        return self._unwrap(r)

    @staticmethod
    def _unwrap(r: httpx.Response) -> Any:
        if r.status_code == 429:
            raise BungieAPIError(429, "Rate limited by Bungie API — please wait a moment.")
        data = r.json()
        error_code = data.get("ErrorCode", 1)
        if error_code != 1:
            raise BungieAPIError(error_code, data.get("Message", "Bungie API error"))
        r.raise_for_status()
        return data.get("Response", data)

    # ── Read operations ───────────────────────────────────────────────────────

    async def get_memberships(self) -> dict[str, Any]:
        return await self._get("/User/GetMembershipsForCurrentUser/")

    async def get_profile(
        self, membership_type: int, membership_id: str, components: list[int]
    ) -> dict[str, Any]:
        return await self._get(
            f"/Destiny2/{membership_type}/Profile/{membership_id}/",
            components=",".join(str(c) for c in components),
        )

    async def get_item_instance(
        self, membership_type: int, membership_id: str, instance_id: str
    ) -> dict[str, Any]:
        return await self._get(
            f"/Destiny2/{membership_type}/Profile/{membership_id}/Item/{instance_id}/",
            components=",".join(
                str(c)
                for c in (COMPONENT_ITEM_INSTANCES, COMPONENT_ITEM_STATS, COMPONENT_ITEM_SOCKETS)
            ),
        )

    # ── Write operations (all audit-logged) ───────────────────────────────────

    async def transfer_item(
        self,
        item_hash: int,
        instance_id: str,
        character_id: str,
        membership_type: int,
        to_vault: bool,
        stack_size: int = 1,
    ) -> None:
        body = {
            "itemReferenceHash": item_hash,
            "stackSize": stack_size,
            "transferToVault": to_vault,
            "itemId": instance_id,
            "characterId": character_id,
            "membershipType": membership_type,
        }
        await self._post("/Destiny2/Actions/Items/TransferItem/", body)
        self._audit.log("transfer_item", body)

    async def equip_item(
        self, instance_id: str, character_id: str, membership_type: int
    ) -> None:
        body = {
            "itemId": instance_id,
            "characterId": character_id,
            "membershipType": membership_type,
        }
        await self._post("/Destiny2/Actions/Items/EquipItem/", body)
        self._audit.log("equip_item", body)

    async def equip_items(
        self, instance_ids: list[str], character_id: str, membership_type: int
    ) -> list[dict[str, Any]]:
        """Returns per-item equip results: [{itemInstanceId, equipStatus}, ...]
        where equipStatus 1 means success."""
        body = {
            "itemIds": instance_ids,
            "characterId": character_id,
            "membershipType": membership_type,
        }
        response = await self._post("/Destiny2/Actions/Items/EquipItems/", body)
        self._audit.log("equip_items", body)
        results: list[dict[str, Any]] = response.get("equipResults", [])
        return results

    async def snapshot_loadout(
        self,
        loadout_index: int,
        character_id: str,
        membership_type: int,
        name_hash: int,
        icon_hash: int,
        color_hash: int,
    ) -> None:
        """Save the character's currently equipped items into a loadout slot."""
        body = {
            "loadoutIndex": loadout_index,
            "characterId": character_id,
            "membershipType": membership_type,
            "nameHash": name_hash,
            "iconHash": icon_hash,
            "colorHash": color_hash,
        }
        await self._post("/Destiny2/Actions/Loadouts/SnapshotLoadout/", body)
        self._audit.log("snapshot_loadout", body)

    async def equip_loadout(
        self, loadout_index: int, character_id: str, membership_type: int
    ) -> None:
        body = {
            "loadoutIndex": loadout_index,
            "characterId": character_id,
            "membershipType": membership_type,
        }
        await self._post("/Destiny2/Actions/Loadouts/EquipLoadout/", body)
        self._audit.log("equip_loadout", body)

    async def clear_loadout(
        self, loadout_index: int, character_id: str, membership_type: int
    ) -> None:
        body = {
            "loadoutIndex": loadout_index,
            "characterId": character_id,
            "membershipType": membership_type,
        }
        await self._post("/Destiny2/Actions/Loadouts/ClearLoadout/", body)
        self._audit.log("clear_loadout", body)
