"""All Bungie Platform API I/O lives here (CLAUDE.md API isolation rule).

No route handler, agent node, or tool may call the Bungie API directly —
everything goes through BungieService. Every write operation is recorded via
the injected AuditLogger. The HTTP client is injectable for tests.
"""

from typing import Any

import httpx

from ghostgpt.audit import AuditLogger, NullAuditLogger

BASE_URL = "https://www.bungie.net/Platform"

CLASS_NAMES = {0: "titan", 1: "hunter", 2: "warlock"}

# Profile components GhostGPT requests.
COMPONENT_PROFILE_INVENTORY = 102      # the vault
COMPONENT_CHARACTERS = 200             # class, power, stats
COMPONENT_CHARACTER_INVENTORIES = 201  # unequipped items per character
COMPONENT_CHARACTER_EQUIPMENT = 205    # equipped items per character
COMPONENT_ITEM_SOCKETS = 305           # currently-socketed perks/mods
COMPONENT_ITEM_REUSABLE_PLUGS = 310    # every selectable perk/plug per socket (both columns)

PROFILE_COMPONENTS = [
    COMPONENT_PROFILE_INVENTORY,
    COMPONENT_CHARACTERS,
    COMPONENT_CHARACTER_INVENTORIES,
    COMPONENT_CHARACTER_EQUIPMENT,
    COMPONENT_ITEM_SOCKETS,
    COMPONENT_ITEM_REUSABLE_PLUGS,
]


class BungieAPIError(Exception):
    """A non-success response from the Bungie API.

    `throttle_seconds` is set when Bungie asks us to back off (rate limiting),
    so callers can wait the requested amount before retrying.
    """

    def __init__(self, status: int, message: str, throttle_seconds: float = 0.0) -> None:
        super().__init__(message)
        self.status = status
        self.throttle_seconds = throttle_seconds

    @property
    def is_throttled(self) -> bool:
        return self.status == 429 or self.throttle_seconds > 0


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
            raise BungieAPIError(429, "Rate limited by Bungie API.", throttle_seconds=1.0)
        data = r.json()
        error_code = data.get("ErrorCode", 1)
        throttle = float(data.get("ThrottleSeconds", 0) or 0)
        if error_code != 1:
            raise BungieAPIError(
                error_code,
                data.get("Message", "Bungie API error"),
                throttle_seconds=throttle,
            )
        r.raise_for_status()
        return data.get("Response", data)

    # ── Read operations ───────────────────────────────────────────────────────

    async def get_memberships(self) -> dict[str, Any]:
        return await self._get("/User/GetMembershipsForCurrentUser/")

    async def get_public_milestones(self) -> dict[str, Any]:
        """This week's public milestones (rotating activities + modifiers + reset
        windows). Public data — needs only the API key, not the user's auth."""
        return await self._get("/Destiny2/Milestones/")

    async def get_profile(
        self, membership_type: int, membership_id: str, components: list[int]
    ) -> dict[str, Any]:
        return await self._get(
            f"/Destiny2/{membership_type}/Profile/{membership_id}/",
            components=",".join(str(c) for c in components),
        )

    # ── Write operations (audit-logged) ───────────────────────────────────────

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

    async def pull_from_postmaster(
        self,
        item_hash: int,
        instance_id: str,
        character_id: str,
        membership_type: int,
        stack_size: int = 1,
    ) -> None:
        body = {
            "itemReferenceHash": item_hash,
            "stackSize": stack_size,
            "itemId": instance_id or 0,  # 0 for uninstanced stacks
            "characterId": character_id,
            "membershipType": membership_type,
        }
        await self._post("/Destiny2/Actions/Items/PullFromPostmaster/", body)
        self._audit.log("pull_from_postmaster", body)
