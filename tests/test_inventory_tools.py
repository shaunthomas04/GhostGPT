"""Deterministic tests for the inventory-management tools.

No network: a stub BungieService records transfers (and can simulate a throttle),
and a stub manifest resolves hashes. Proves remove_item / remove_all_items
behavior per CLAUDE.md's "all external calls mockable" rule.
"""

from typing import Any

import pytest

from ghostgpt.bungie_service import BungieAPIError
from ghostgpt.config import settings
from ghostgpt.inventory import POSTMASTER_BUCKET_HASH, SessionContext
from ghostgpt.manifest import ItemDef
from ghostgpt.tools import create_tools

# Item-definition hashes used in the fixture profile.
FATEBRINGER = 100  # weapon (itemType 3)
HELMET = 200       # armor  (itemType 2)
MESSENGER = 300    # weapon (itemType 3)
ENHANCEMENT_CORE = 400  # uninstanced material
EXPLOSIVE_PAYLOAD = 900
OUTLAW = 901
CORKSCREW = 902
FIREFLY = 903


class StubManifest:
    def __init__(self) -> None:
        self._items = {
            FATEBRINGER: ItemDef("Fatebringer", 3, "Hand Cannon", 4, 3, 1234),
            HELMET: ItemDef("Cool Helm", 2, "Helmet", 4, 0, 5678),
            MESSENGER: ItemDef("The Messenger", 3, "Pulse Rifle", 4, 3, 1234),
            ENHANCEMENT_CORE: ItemDef("Enhancement Core", 9, "Material", 3, 3, 0),
        }
        self._plugs = {
            EXPLOSIVE_PAYLOAD: "Explosive Payload",
            OUTLAW: "Outlaw",
            CORKSCREW: "Corkscrew Rifling",
            FIREFLY: "Firefly",
        }
    def item(self, item_hash: int) -> ItemDef | None:
        return self._items.get(item_hash)

    def item_name(self, item_hash: int) -> str:
        d = self._items.get(item_hash)
        if d:
            return d.name
        return self._plugs.get(item_hash, f"[{item_hash}]")


class StubService:
    def __init__(
        self,
        profile: dict[str, Any],
        throttle_first: bool = False,
        network_error_first: bool = False,
        no_room: bool = False,
    ) -> None:
        self._profile = profile
        self.transfers: list[str] = []
        self.pulls: list[str] = []
        self._throttle_remaining = 1 if throttle_first else 0
        self._network_errors_remaining = 1 if network_error_first else 0
        self._no_room = no_room

    async def get_profile(self, *_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return self._profile

    async def transfer_item(
        self,
        item_hash: int,
        instance_id: str,
        character_id: str,
        membership_type: int,
        to_vault: bool,
        stack_size: int = 1,
    ) -> None:
        if self._throttle_remaining > 0:
            self._throttle_remaining -= 1
            raise BungieAPIError(429, "throttled", throttle_seconds=0.01)
        if self._network_errors_remaining > 0:
            self._network_errors_remaining -= 1
            # Status 0 = the service layer's marker for a transport error/timeout.
            raise BungieAPIError(0, "Network error talking to Bungie (ReadTimeout).")
        if self._no_room:
            raise BungieAPIError(1642, "There are no spaces remaining in that inventory.")
        self.transfers.append(instance_id)

    async def pull_from_postmaster(
        self,
        item_hash: int,
        instance_id: str,
        character_id: str,
        membership_type: int,
        stack_size: int = 1,
    ) -> None:
        if self._no_room:
            raise BungieAPIError(1642, "There are no spaces remaining in that inventory.")
        self.pulls.append(instance_id or f"hash:{item_hash}")


def _item(item_hash: int, instance_id: str) -> dict[str, Any]:
    return {"itemHash": item_hash, "itemInstanceId": instance_id}


def _profile() -> dict[str, Any]:
    return {
        "characters": {
            "data": {
                "char1": {
                    "classType": 0,
                    "light": 2000,
                    "dateLastPlayed": "2024-01-01T00:00:00Z",
                }
            }
        },
        "profileInventory": {"data": {"items": [_item(FATEBRINGER, "fb_vault")]}},
        "characterInventories": {
            "data": {
                "char1": {
                    "items": [
                        _item(FATEBRINGER, "fb_ep"),
                        _item(FATEBRINGER, "fb_outlaw"),
                        _item(HELMET, "helm_bag"),
                    ]
                }
            }
        },
        "characterEquipment": {
            "data": {
                "char1": {
                    "items": [
                        _item(FATEBRINGER, "fb_equipped"),
                        _item(HELMET, "helm_equipped"),
                    ]
                }
            }
        },
        "itemComponents": {
            "sockets": {
                "data": {
                    "fb_ep": {"sockets": [{"plugHash": EXPLOSIVE_PAYLOAD, "isVisible": True}]},
                    "fb_outlaw": {"sockets": [{"plugHash": OUTLAW, "isVisible": True}]},
                }
            },
            # Reusable plugs expose every selectable perk in both columns; only
            # fb_ep carries the full roll (barrel + extra trait options).
            "reusablePlugs": {
                "data": {
                    "fb_ep": {
                        "plugs": {
                            "0": [{"plugItemHash": CORKSCREW}],
                            "3": [{"plugItemHash": EXPLOSIVE_PAYLOAD}, {"plugItemHash": FIREFLY}],
                        }
                    }
                }
            },
        },
    }


def _two_char_profile() -> dict[str, Any]:
    """A Hunter (char_h, current) holding The Messenger + a helmet, plus a Warlock
    (char_w) with its own helmet. char_h is the most recently played."""
    return {
        "characters": {
            "data": {
                "char_h": {
                    "classType": 1,
                    "light": 2000,
                    "dateLastPlayed": "2024-02-01T00:00:00Z",
                },
                "char_w": {
                    "classType": 2,
                    "light": 2000,
                    "dateLastPlayed": "2024-01-01T00:00:00Z",
                },
            }
        },
        "profileInventory": {"data": {"items": []}},
        "characterInventories": {
            "data": {
                "char_h": {"items": [_item(MESSENGER, "msg_hunter"), _item(HELMET, "helm_h")]},
                "char_w": {"items": [_item(HELMET, "helm_w")]},
            }
        },
        "characterEquipment": {"data": {"char_h": {"items": []}, "char_w": {"items": []}}},
        "itemComponents": {"sockets": {"data": {}}},
    }


def _postmaster_item(item_hash: int, instance_id: str = "", quantity: int = 1) -> dict[str, Any]:
    entry: dict[str, Any] = {"itemHash": item_hash, "bucketHash": POSTMASTER_BUCKET_HASH}
    if instance_id:
        entry["itemInstanceId"] = instance_id
    if quantity != 1:
        entry["quantity"] = quantity
    return entry


def _postmaster_profile() -> dict[str, Any]:
    """A Titan whose Postmaster holds an instanced weapon and a material stack."""
    return {
        "characters": {
            "data": {
                "char1": {"classType": 0, "light": 2000, "dateLastPlayed": "2024-01-01T00:00:00Z"}
            }
        },
        "profileInventory": {"data": {"items": []}},
        "characterInventories": {
            "data": {
                "char1": {
                    "items": [
                        _postmaster_item(MESSENGER, "msg_post"),
                        _postmaster_item(ENHANCEMENT_CORE, quantity=3),
                        _item(FATEBRINGER, "fb_bag"),  # a normal item, not in the postmaster
                    ]
                }
            }
        },
        "characterEquipment": {"data": {"char1": {"items": []}}},
        "itemComponents": {"sockets": {"data": {}}},
    }


def _tools(service: StubService) -> dict[str, Any]:
    ctx = SessionContext(
        service=service,  # type: ignore[arg-type]
        manifest=StubManifest(),  # type: ignore[arg-type]
        membership_type=3,
        membership_id="m1",
    )
    return {t.name: t for t in create_tools(ctx)}


@pytest.fixture(autouse=True)
def _fast_transfers(monkeypatch: pytest.MonkeyPatch) -> None:
    # No pacing delay during tests.
    monkeypatch.setattr(settings, "transfer_delay_seconds", 0.0)


async def test_remove_item_moves_all_matching_unequipped() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["remove_item"].ainvoke({"name": "Fatebringer"})

    # Both unequipped character Fatebringers move; vault + equipped are not transferred.
    assert sorted(service.transfers) == ["fb_ep", "fb_outlaw"]
    assert "Moved 2" in result
    assert "equipped" in result.lower()


async def test_remove_item_perk_filter() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["remove_item"].ainvoke(
        {"name": "Fatebringer", "perk": "explosive payload"}
    )

    assert service.transfers == ["fb_ep"]
    assert "Moved 1" in result


async def test_remove_item_not_found() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["remove_item"].ainvoke({"name": "Gjallarhorn"})

    assert service.transfers == []
    assert "Couldn't find" in result


async def test_remove_item_fuzzy_matches_typo() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    # Mistyped / voice-garbled name still resolves to the owned Fatebringer.
    result = await tools["remove_item"].ainvoke({"name": "fate bringer"})

    assert sorted(service.transfers) == ["fb_ep", "fb_outlaw"]
    assert "Fatebringer" in result
    assert "best match" in result


async def test_remove_all_armor_executes_immediately_and_skips_equipped() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["remove_all_items"].ainvoke({"category": "armor"})

    # No confirmation step: the unequipped helmet moves now; equipped one skipped.
    assert service.transfers == ["helm_bag"]
    assert "Moved 1" in result


async def test_remove_all_weapons_executes_immediately() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    await tools["remove_all_items"].ainvoke({"category": "weapons"})

    # Both unequipped character Fatebringers move (vault + equipped excluded).
    assert sorted(service.transfers) == ["fb_ep", "fb_outlaw"]


async def test_remove_item_fuzzy_perk() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    # Garbled perk name still resolves to "Explosive Payload".
    result = await tools["remove_item"].ainvoke(
        {"name": "Fatebringer", "perk": "explosiv payload"}
    )

    assert service.transfers == ["fb_ep"]
    assert "Moved 1" in result


async def test_remove_item_vault_full_is_surfaced() -> None:
    service = StubService(_profile(), no_room=True)
    tools = _tools(service)

    result = await tools["remove_item"].ainvoke({"name": "Fatebringer"})

    assert service.transfers == []  # the no-room transfer is not recorded
    assert "vault is full" in result.lower()


async def test_move_item_vault_to_character() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["move_item"].ainvoke({"names": ["Fatebringer"], "destination": "titan"})

    # Only the vaulted Fatebringer isn't already on the Titan (and isn't equipped).
    assert service.transfers == ["fb_vault"]
    assert "Fatebringer" in result
    assert "Titan" in result


async def test_move_item_character_to_character_routes_via_vault() -> None:
    service = StubService(_two_char_profile())
    tools = _tools(service)

    result = await tools["move_item"].ainvoke(
        {"names": ["The Messenger"], "destination": "warlock"}
    )

    # Hunter -> vault -> Warlock is two TransferItem calls for the same instance.
    assert service.transfers == ["msg_hunter", "msg_hunter"]
    assert "Messenger" in result


async def test_move_item_moves_only_one_of_many() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    # Two unequipped Fatebringers sit on the Titan; moving to the vault takes one.
    result = await tools["move_item"].ainvoke({"names": ["Fatebringer"], "destination": "vault"})

    assert len(service.transfers) == 1
    assert "Moved Fatebringer" in result


async def test_move_item_all_copies() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    # all_copies moves BOTH unequipped Fatebringers in one call; the equipped one
    # is skipped and reported, and the vault copy is already at the destination.
    result = await tools["move_item"].ainvoke(
        {"names": ["Fatebringer"], "destination": "vault", "all_copies": True}
    )

    assert sorted(service.transfers) == ["fb_ep", "fb_outlaw"]
    assert "Fatebringer ×2" in result
    assert "Skipped 1 equipped" in result


async def test_move_item_multiple_names_one_call() -> None:
    service = StubService(_two_char_profile())
    tools = _tools(service)

    # Several items named in one prompt travel in ONE tool call (typos included);
    # Hunter -> Warlock routes each through the vault (two transfers per item).
    result = await tools["move_item"].ainvoke(
        {"names": ["the mesenger", "cool helm"], "destination": "warlock"}
    )

    assert service.transfers == ["msg_hunter", "msg_hunter", "helm_h", "helm_h"]
    assert "The Messenger" in result
    assert "Cool Helm" in result


async def test_move_item_unknown_name_among_multiple_is_not_fatal() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["move_item"].ainvoke(
        {"names": ["Fatebringer", "Gjallarhorn"], "destination": "titan"}
    )

    # The known weapon still moves; the unknown one is reported alongside.
    assert service.transfers == ["fb_vault"]
    assert "Moved Fatebringer" in result
    assert "Gjallarhorn" in result


async def test_move_item_by_instance_id() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["move_item"].ainvoke(
        {"destination": "titan", "instance_id": "fb_vault"}
    )

    assert service.transfers == ["fb_vault"]
    assert "Titan" in result


async def test_remove_item_by_instance_id() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["remove_item"].ainvoke({"instance_id": "fb_ep"})

    assert service.transfers == ["fb_ep"]
    assert "vault" in result.lower()


async def test_inspect_item_shows_full_perks_and_ids() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["inspect_item"].ainvoke({"name": "Fatebringer"})

    # Both columns from the reusable plugs are surfaced for the precise roll.
    assert "id:fb_ep" in result
    assert "corkscrew rifling" in result.lower()
    assert "firefly" in result.lower()
    assert "explosive payload" in result.lower()


async def test_get_characters_marks_current() -> None:
    service = StubService(_two_char_profile())
    tools = _tools(service)

    result = await tools["get_characters"].ainvoke({})

    # char_h (Hunter) was played most recently.
    assert "Hunter — power 2000 — id:char_h (current)" in result
    assert "char_w (current)" not in result


async def test_move_item_defaults_to_current_guardian() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    # No destination given → goes to the current guardian (the Titan).
    result = await tools["move_item"].ainvoke({"names": ["Fatebringer"]})

    assert service.transfers == ["fb_vault"]
    assert "Titan" in result


async def test_move_item_destination_me_alias() -> None:
    service = StubService(_profile())
    tools = _tools(service)

    result = await tools["move_item"].ainvoke({"names": ["Fatebringer"], "destination": "me"})

    assert service.transfers == ["fb_vault"]
    assert "Titan" in result


async def test_remove_all_defaults_to_current_guardian() -> None:
    service = StubService(_two_char_profile())
    tools = _tools(service)

    # No class → only the current guardian's (Hunter's) armor moves.
    result = await tools["remove_all_items"].ainvoke({"category": "armor"})

    assert service.transfers == ["helm_h"]
    assert "current" in result.lower()


async def test_remove_all_all_characters_alias() -> None:
    service = StubService(_two_char_profile())
    tools = _tools(service)

    result = await tools["remove_all_items"].ainvoke(
        {"category": "armor", "character_class": "all"}
    )

    assert sorted(service.transfers) == ["helm_h", "helm_w"]
    assert "Moved 2" in result


async def test_list_postmaster() -> None:
    service = StubService(_postmaster_profile())
    tools = _tools(service)

    result = await tools["list_postmaster"].ainvoke({})

    assert "The Messenger" in result
    assert "Enhancement Core" in result
    assert "x3" in result  # the material stack quantity


async def test_pull_everything_from_postmaster() -> None:
    service = StubService(_postmaster_profile())
    tools = _tools(service)

    result = await tools["pull_from_postmaster"].ainvoke({})

    # Instanced item by id, uninstanced material by hash.
    assert sorted(service.pulls) == ["hash:400", "msg_post"]
    assert "Pulled 2" in result


async def test_pull_postmaster_by_name() -> None:
    service = StubService(_postmaster_profile())
    tools = _tools(service)

    result = await tools["pull_from_postmaster"].ainvoke({"name": "messenger"})

    assert service.pulls == ["msg_post"]
    assert "Pulled 1" in result


async def test_postmaster_items_excluded_from_normal_index() -> None:
    service = StubService(_postmaster_profile())
    tools = _tools(service)

    # The Messenger is only in the postmaster; search (normal index) shouldn't find it.
    search = await tools["search_item"].ainvoke({"name": "messenger"})
    assert "No item matching" in search

    # But the normal bag item is found.
    found = await tools["search_item"].ainvoke({"name": "fatebringer"})
    assert "fb_bag" in found


async def test_throttle_is_retried() -> None:
    service = StubService(_profile(), throttle_first=True)
    tools = _tools(service)

    result = await tools["remove_item"].ainvoke(
        {"name": "Fatebringer", "perk": "explosive payload"}
    )

    # The first transfer attempt throttles, then succeeds on retry.
    assert service.transfers == ["fb_ep"]
    assert "Moved 1" in result


async def test_network_error_is_retried() -> None:
    # A transient transport error (status 0) mid-write — the failure mode live
    # optimizer runs hit — retries with backoff instead of failing the item.
    service = StubService(_profile(), network_error_first=True)
    tools = _tools(service)

    result = await tools["remove_item"].ainvoke(
        {"name": "Fatebringer", "perk": "explosive payload"}
    )

    assert service.transfers == ["fb_ep"]
    assert "Moved 1" in result
