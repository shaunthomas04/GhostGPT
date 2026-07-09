"""All Bungie Platform API I/O lives here (CLAUDE.md API isolation rule).

No route handler, agent node, or tool may call the Bungie API directly —
everything goes through BungieService. Every write operation is recorded via
the injected AuditLogger. The HTTP client is injectable for tests.
"""

import asyncio
from typing import Any

import httpx

from ghostgpt.audit import AuditLogger, NullAuditLogger

# Transient network failures (read/connect timeouts, dropped connections) are common
# against Bungie and have empty string forms, so an uncaught one surfaces as a blank
# error. Reads are retried a few times with linear backoff; writes are never retried
# (a transfer that timed out may still have executed server-side).
_TRANSIENT_RETRIES = 3
_RETRY_BACKOFF_SECONDS = 0.5

BASE_URL = "https://www.bungie.net/Platform"
# The Post Game Carnage Report is served from a separate host; requesting it from
# the normal base URL returns an empty body.
STATS_BASE_URL = "https://stats.bungie.net/Platform"

CLASS_NAMES = {0: "titan", 1: "hunter", 2: "warlock"}

# Profile components GhostGPT requests.
COMPONENT_PROFILE_INVENTORY = 102      # the vault
COMPONENT_CHARACTERS = 200             # class, power, stats
COMPONENT_CHARACTER_INVENTORIES = 201  # unequipped items per character
COMPONENT_CHARACTER_EQUIPMENT = 205    # equipped items per character
COMPONENT_ITEM_INSTANCES = 300         # per-instance energy capacity (build engine)
COMPONENT_ITEM_STATS = 304             # per-instance final stats (build engine)
COMPONENT_ITEM_SOCKETS = 305           # currently-socketed perks/mods
COMPONENT_ITEM_REUSABLE_PLUGS = 310    # every selectable perk/plug per socket (both columns)
COMPONENT_CHARACTER_ACTIVITIES = 204   # available activities + live modifiers (weekly report)
COMPONENT_METRICS = 1100               # tracked metrics (e.g. Trials flawless count)
COMPONENT_STRING_VARIABLES = 1200      # profile string variables ({var:N} in modifier text)

PROFILE_COMPONENTS = [
    COMPONENT_PROFILE_INVENTORY,
    COMPONENT_CHARACTERS,
    COMPONENT_CHARACTER_INVENTORIES,
    COMPONENT_CHARACTER_EQUIPMENT,
    COMPONENT_ITEM_INSTANCES,
    COMPONENT_ITEM_STATS,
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

    async def _request(self, method: str, path: str, *, retry: bool, **kwargs: Any) -> Any:
        """Send one request, retrying transient transport errors on reads. A transport
        error that exhausts its retries (or any error on a non-retryable write) is
        re-raised as a BungieAPIError so callers see a clear, catchable message rather
        than a raw, empty-stringed httpx timeout."""
        attempt = 0
        while True:
            try:
                return self._unwrap(await self._client.request(method, path, **kwargs))
            except httpx.TransportError as exc:
                if not retry or attempt >= _TRANSIENT_RETRIES:
                    raise BungieAPIError(
                        0, f"Network error talking to Bungie ({type(exc).__name__})."
                    ) from exc
                attempt += 1
                await asyncio.sleep(_RETRY_BACKOFF_SECONDS * attempt)

    async def _get(self, path: str, **params: Any) -> Any:
        return await self._request("GET", path, retry=True, params=params or None)

    async def _post(
        self, path: str, body: dict[str, Any], retry: bool = False, timeout: float | None = None
    ) -> Any:
        # Some writes (socket inserts) are slow on Bungie's side, so allow a per-call
        # timeout override above the client default.
        extra = {"timeout": timeout} if timeout is not None else {}
        return await self._request("POST", path, retry=retry, json=body, **extra)

    @staticmethod
    def _unwrap(r: httpx.Response) -> Any:
        if r.status_code == 429:
            raise BungieAPIError(429, "Rate limited by Bungie API.", throttle_seconds=1.0)
        try:
            data = r.json()
        except ValueError:
            # Non-JSON body (e.g. an empty response or an HTML error page) — surface
            # a clean error instead of a raw JSONDecodeError.
            raise BungieAPIError(
                r.status_code, f"Bungie returned a non-JSON response ({r.status_code})."
            ) from None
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

    async def get_profile(
        self, membership_type: int, membership_id: str, components: list[int]
    ) -> dict[str, Any]:
        return await self._get(
            f"/Destiny2/{membership_type}/Profile/{membership_id}/",
            components=",".join(str(c) for c in components),
        )

    async def get_activity_history(
        self,
        membership_type: int,
        membership_id: str,
        character_id: str,
        mode: int = 0,
        count: int = 10,
        page: int = 0,
    ) -> dict[str, Any]:
        """A character's recent activities, newest first. `mode` is a
        DestinyActivityModeType (0 = all, 4 = raid, 5 = PvP, 82 = dungeon, ...)."""
        return await self._get(
            f"/Destiny2/{membership_type}/Account/{membership_id}"
            f"/Character/{character_id}/Stats/Activities/",
            mode=mode,
            count=count,
            page=page,
        )

    async def get_post_game_carnage_report(self, activity_id: str) -> dict[str, Any]:
        """The full participant roster + per-player stats for one activity instance.
        Served from stats.bungie.net (absolute URL overrides the client base URL)."""
        return await self._get(
            f"{STATS_BASE_URL}/Destiny2/Stats/PostGameCarnageReport/{activity_id}/"
        )

    async def get_historical_stats_for_account(
        self, membership_type: int, membership_id: str
    ) -> dict[str, Any]:
        """Account-wide historical stats, merged across all of a player's
        characters (`mergedAllCharacters.results` keyed by mode group)."""
        return await self._get(
            f"/Destiny2/{membership_type}/Account/{membership_id}/Stats/"
        )

    async def get_historical_stats(
        self,
        membership_type: int,
        membership_id: str,
        character_id: str,
        modes: int,
    ) -> dict[str, Any]:
        """One character's historical stats filtered to a single activity mode
        (DestinyActivityModeType), keyed by the mode's camelCase name — e.g.
        `modes=69` returns `{"pvpCompetitive": {"allTime": {...}}}`. Used for modes
        the account-merge endpoint doesn't break out (Competitive, Quickplay)."""
        return await self._get(
            f"/Destiny2/{membership_type}/Account/{membership_id}"
            f"/Character/{character_id}/Stats/",
            modes=modes,
        )

    async def search_player_by_bungie_name(self, name: str, code: int) -> list[dict[str, Any]]:
        """Find Destiny accounts by global Bungie name ("Guardian#1234"). Searches
        all platforms (membershipType -1); returns matching userInfoCards."""
        result = await self._post(
            "/Destiny2/SearchDestinyPlayerByBungieName/-1/",
            {"displayName": name, "displayNameCode": code},
            retry=True,  # an idempotent read, safe to retry on transient timeouts
        )
        return result if isinstance(result, list) else []

    async def get_aggregate_activity_stats(
        self, membership_type: int, membership_id: str, character_id: str
    ) -> dict[str, Any]:
        """Per-activity completion counts for one character — used to total a
        player's clears of a specific activity (e.g. King's Fall)."""
        return await self._get(
            f"/Destiny2/{membership_type}/Account/{membership_id}"
            f"/Character/{character_id}/Stats/AggregateActivityStats/"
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

    async def equip_items(
        self, instance_ids: list[str], character_id: str, membership_type: int
    ) -> dict[str, Any]:
        """Equip several items on a character in ONE call (Bungie EquipItems). The items
        must already be on the character. Returns Bungie's per-item equip results so the
        caller can see which succeeded. Audited like every other write."""
        body = {
            "itemIds": [int(i) for i in instance_ids],
            "characterId": character_id,
            "membershipType": membership_type,
        }
        result = await self._post("/Destiny2/Actions/Items/EquipItems/", body)
        self._audit.log("equip_items", body)
        return result if isinstance(result, dict) else {}

    async def insert_socket_plug_free(
        self,
        item_id: str,
        plug_item_hash: int,
        socket_index: int,
        character_id: str,
        membership_type: int,
        socket_array_type: int = 0,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Socket a plug (e.g. an armor stat mod) into one of an item's sockets via
        Bungie's InsertSocketPlugFree. These writes are slow, so pass a generous
        `timeout`. Returns Bungie's response (the updated item) on success."""
        body = {
            "plug": {
                "socketIndex": socket_index,
                "socketArrayType": socket_array_type,
                "plugItemHash": plug_item_hash,
            },
            "itemId": item_id,
            "characterId": character_id,
            "membershipType": membership_type,
        }
        result = await self._post(
            "/Destiny2/Actions/Items/InsertSocketPlugFree/", body, timeout=timeout
        )
        self._audit.log("insert_socket_plug_free", body)
        return result if isinstance(result, dict) else {}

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
