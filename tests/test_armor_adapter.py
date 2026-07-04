"""Tests for the live profile → ArmorPiece adapter.

Offline: a synthetic profile dict (the shape Bungie returns) plus a stub manifest. The
focus is the tricky part — recovering each piece's fixed `base` by stripping the
currently-socketed stat mod/tuning, while leaving masterwork and the archetype roll in.
"""

from ghostgpt.build_engine.armor_adapter import (
    armor_pieces_from_profile,
    artifice_socket_info,
    equipped_exotic_armor,
    tuning_socket_options,
)
from ghostgpt.build_engine.stat_calculator import STAT_HASHES
from ghostgpt.manifest import ItemDef

H, G = STAT_HASHES["health"], STAT_HASHES["grenade"]
W, S = STAT_HASHES["weapons"], STAT_HASHES["super"]
HELMET_BUCKET = 3448274439

# Hashes used in the synthetic profile.
HELM, EXO_HELM, HUNTER_HELM = 1001, 1002, 1003
HEALTH_MOD, FUNC_MOD, TUNING = 2001, 2002, 2003
EMPTY_TUNING, BALANCED, TRADE_HS, TRADE_HW, UPGRADE = 2004, 2005, 2006, 2007, 2008
GRENADE_FORGED, ARTIFICE_INTRINSIC, EMPTY_MOD = 2009, 2010, 2011
LOCKED_ARTIFICE = 2012


class StubManifest:
    def __init__(self, defs: dict[int, ItemDef], item_sets: dict[int, int] | None = None) -> None:
        self._defs = defs
        self._item_sets = item_sets or {}

    def item(self, item_hash: int) -> ItemDef | None:
        return self._defs.get(item_hash)

    def item_set(self, item_hash: int) -> int | None:
        return self._item_sets.get(item_hash)


def _armor(name: str, *, exotic: bool = False, cls: int = 0) -> ItemDef:
    return ItemDef(name, 2, "Helmet", 6 if exotic else 4, cls, HELMET_BUCKET)


def _manifest() -> StubManifest:
    all_plus_one = {h: 1 for h in STAT_HASHES.values()}
    return StubManifest({
        HELM: _armor("Legendary Helm"),
        EXO_HELM: _armor("Hazardous Helm", exotic=True),
        HUNTER_HELM: _armor("Hunter Helm", cls=1),
        # A general stat mod: +10 health (cost 3).
        HEALTH_MOD: ItemDef("Health Mod", 19, "Armor Mod", 4, 3, 0, {H: 10}, 3),
        # A functional mod: no stats, costs 1 energy.
        FUNC_MOD: ItemDef("Heavy Ammo Finder", 19, "Armor Mod", 4, 3, 0, {}, 1),
        # A tuning plug: +5 weapons / -5 grenade.
        TUNING: ItemDef("Tuning", 19, "Tuning", 4, 3, 0, {W: 5, G: -5}, 0),
        # The tuning socket's plugs (shapes match live data).
        EMPTY_TUNING: ItemDef("Empty Tuning Mod Socket", 19, "", 2, 3, 0, {}, 0),
        BALANCED: ItemDef("Balanced Tuning", 19, "General Armor Mod", 4, 3, 0, all_plus_one, 0),
        TRADE_HS: ItemDef("+Health / -Super", 19, "General Armor Mod", 4, 3, 0, {H: 5, S: -5}, 0),
        TRADE_HW: ItemDef("+Health / -Weapons", 19, "General Armor Mod", 4, 3, 0, {H: 5, W: -5}, 0),
        # The masterwork-track plug: SAME +1-to-all shape as Balanced, different name —
        # its socket must never be mistaken for the tuning socket.
        UPGRADE: ItemDef("Upgrade Armor", 19, "", 2, 3, 0, all_plus_one, 0),
        # Artifice: the +3 Forged mod, the intrinsic marker perk, an empty mod socket.
        GRENADE_FORGED: ItemDef("Grenade Forged", 19, "Artifice Armor Mod", 2, 3, 0, {G: 3}, 0),
        ARTIFICE_INTRINSIC: ItemDef("Artifice Armor", 19, "Intrinsic", 2, 3, 0, {}, 0),
        EMPTY_MOD: ItemDef("Empty Mod Socket", 19, "", 2, 3, 0, {}, 0),
        # A legacy exotic's not-yet-upgraded artifice socket.
        LOCKED_ARTIFICE: ItemDef("Locked Artifice Socket", 19, "Artifice Armor Mod", 2, 3, 0, {}, 0),
    })


def _profile(items: list[dict], components: dict) -> dict:
    return {
        "characterEquipment": {"data": {"char1": {"items": items}}},
        "itemComponents": components,
    }


def test_base_strips_the_socketed_stat_mod_and_tuning() -> None:
    # Live stats include a +10 health stat mod and a +5/-5 tuning trade; base must
    # subtract both, leaving the archetype roll + masterwork untouched.
    profile = _profile(
        [{"itemHash": HELM, "itemInstanceId": "i1"}],
        {
            "stats": {"data": {"i1": {"stats": {
                str(H): {"value": 68}, str(G): {"value": 35}, str(W): {"value": 25}
            }}}},
            "instances": {"data": {"i1": {"energy": {"energyCapacity": 10}}}},
            "sockets": {"data": {"i1": {"sockets": [
                {"plugHash": HEALTH_MOD}, {"plugHash": FUNC_MOD}, {"plugHash": TUNING}
            ]}}},
        },
    )
    [piece] = armor_pieces_from_profile(profile, _manifest(), "titan")
    # health 68-10=58, weapons 25-5=20, grenade 35-(-5)=40.
    assert piece.base.get("health") == 58
    assert piece.base.get("weapons") == 20
    assert piece.base.get("grenade") == 40
    assert piece.slot == "helmet" and piece.class_name == "titan" and not piece.is_exotic
    assert piece.energy_capacity == 10
    # Reserved = functional mod (1); the stat-mod socket is freed for re-optimization.
    assert piece.reserved_energy == 1
    assert piece.available_energy == 9


def test_exotic_flag_and_class_filter() -> None:
    profile = _profile(
        [
            {"itemHash": EXO_HELM, "itemInstanceId": "exo"},
            {"itemHash": HUNTER_HELM, "itemInstanceId": "hunter"},  # wrong class
        ],
        {
            "stats": {"data": {
                "exo": {"stats": {str(H): {"value": 30}}},
                "hunter": {"stats": {str(H): {"value": 99}}},
            }},
            "instances": {"data": {}},
            "sockets": {"data": {}},
        },
    )
    pieces = armor_pieces_from_profile(profile, _manifest(), "titan")
    assert [p.instance_id for p in pieces] == ["exo"]
    assert pieces[0].is_exotic


def test_equipped_exotic_armor_is_detected() -> None:
    # The optimizer locks whatever exotic armor is currently worn — not a named one.
    items = [
        {"itemHash": HELM, "itemInstanceId": "legendary"},   # equipped legendary
        {"itemHash": EXO_HELM, "itemInstanceId": "exo"},      # equipped exotic
    ]
    raw = {"characterEquipment": {"data": {"char1": {"items": items}}}}
    assert equipped_exotic_armor(raw, _manifest(), "char1") == "exo"


def test_no_equipped_exotic_returns_none() -> None:
    items = [{"itemHash": HELM, "itemInstanceId": "legendary"}]
    raw = {"characterEquipment": {"data": {"char1": {"items": items}}}}
    assert equipped_exotic_armor(raw, _manifest(), "char1") is None


def test_pieces_without_stats_are_skipped() -> None:
    profile = _profile(
        [{"itemHash": HELM, "itemInstanceId": "nostats"}],
        {"stats": {"data": {}}, "instances": {"data": {}}, "sockets": {"data": {}}},
    )
    assert armor_pieces_from_profile(profile, _manifest(), "titan") == []


# ── gear tier + tuning socket (shapes mirror the live probe data) ─────────────


def _tier5_components() -> dict:
    """A Tier-5 piece: masterwork "Upgrade Armor" socket first (a decoy — same
    investment shape as Balanced), then the real tuning socket holding the empty
    plug, with the piece's trades + Balanced as reusable options."""
    return {
        "stats": {"data": {"i1": {"stats": {str(H): {"value": 30}}}}},
        "instances": {"data": {"i1": {"energy": {"energyCapacity": 10}, "gearTier": 5}}},
        "sockets": {"data": {"i1": {"sockets": [
            {"plugHash": HEALTH_MOD, "isVisible": True, "isEnabled": True},
            {"plugHash": UPGRADE, "isVisible": True, "isEnabled": True},
            {"plugHash": EMPTY_TUNING, "isVisible": True, "isEnabled": True},
        ]}}},
        "reusablePlugs": {"data": {"i1": {"plugs": {
            "1": [{"plugItemHash": UPGRADE}],
            "2": [
                {"plugItemHash": BALANCED},
                {"plugItemHash": TRADE_HS},
                {"plugItemHash": TRADE_HW},
            ],
        }}}},
    }


def test_tuning_socket_options_reads_the_tier5_socket() -> None:
    result = tuning_socket_options(_manifest(), _tier5_components(), "i1")
    assert result is not None
    index, trades, balanced = result
    assert index == 2  # the Upgrade Armor decoy at index 1 was not mistaken for it
    assert trades == (("health", "super"), ("health", "weapons"))
    assert balanced


def test_tuning_socket_options_skips_a_locked_invisible_socket() -> None:
    # Lower tiers show the tuning socket but locked (isVisible=False, live-verified).
    components = _tier5_components()
    components["sockets"]["data"]["i1"]["sockets"][2]["isVisible"] = False
    assert tuning_socket_options(_manifest(), components, "i1") is None


def test_pieces_carry_gear_tier_and_tuning_options() -> None:
    profile = _profile([{"itemHash": HELM, "itemInstanceId": "i1"}], _tier5_components())
    [p] = armor_pieces_from_profile(profile, _manifest(), "titan")
    assert p.gear_tier == 5
    assert p.tuning_trades == (("health", "super"), ("health", "weapons"))
    assert p.tuning_balanced


def test_artifice_piece_with_forged_mod_is_detected_and_stripped() -> None:
    # Live shape (Mark of Contests): the Forged mod socketed, intrinsic right after.
    profile = _profile(
        [{"itemHash": HELM, "itemInstanceId": "i1"}],
        {
            "stats": {"data": {"i1": {"stats": {
                str(H): {"value": 30}, str(G): {"value": 23}
            }}}},
            "instances": {"data": {"i1": {"energy": {"energyCapacity": 10}, "gearTier": 0}}},
            "sockets": {"data": {"i1": {"sockets": [
                {"plugHash": FUNC_MOD},
                {"plugHash": GRENADE_FORGED},
                {"plugHash": ARTIFICE_INTRINSIC},
            ]}}},
        },
    )
    assert artifice_socket_info(_manifest(), profile["itemComponents"], "i1") == (1, "grenade")
    [p] = armor_pieces_from_profile(profile, _manifest(), "titan")
    assert p.is_artifice and p.artifice_current == "grenade"
    assert p.base.get("grenade") == 20  # the socketed +3 is the optimizer's to re-choose


def test_artifice_piece_with_empty_socket_found_via_intrinsic() -> None:
    # No Forged mod socketed: the intrinsic marks the piece, and the artifice socket
    # sits immediately before it (live-observed layout).
    components = {
        "stats": {"data": {"i1": {"stats": {str(H): {"value": 30}}}}},
        "instances": {"data": {"i1": {"energy": {"energyCapacity": 10}}}},
        "sockets": {"data": {"i1": {"sockets": [
            {"plugHash": FUNC_MOD},
            {"plugHash": EMPTY_MOD},
            {"plugHash": ARTIFICE_INTRINSIC},
        ]}}},
    }
    assert artifice_socket_info(_manifest(), components, "i1") == (1, None)


def test_non_artifice_piece_has_no_artifice_socket() -> None:
    assert artifice_socket_info(_manifest(), _tier5_components(), "i1") is None
    profile = _profile([{"itemHash": HELM, "itemInstanceId": "i1"}], _tier5_components())
    [p] = armor_pieces_from_profile(profile, _manifest(), "titan")
    assert not p.is_artifice and p.artifice_current is None


def test_locked_artifice_socket_is_flagged_but_grants_nothing() -> None:
    # A legacy exotic whose artifice socket needs its in-game upgrade: flagged so the
    # report can suggest upgrading, but never treated as active artifice.
    profile = _profile(
        [{"itemHash": EXO_HELM, "itemInstanceId": "i1"}],
        {
            "stats": {"data": {"i1": {"stats": {str(H): {"value": 30}}}}},
            "instances": {"data": {"i1": {"energy": {"energyCapacity": 10}, "gearTier": 0}}},
            "sockets": {"data": {"i1": {"sockets": [
                {"plugHash": FUNC_MOD},
                {"plugHash": LOCKED_ARTIFICE},
            ]}}},
        },
    )
    [p] = armor_pieces_from_profile(profile, _manifest(), "titan")
    assert p.artifice_locked
    assert not p.is_artifice and p.artifice_current is None


def test_legacy_pieces_have_no_tier_and_no_tuning() -> None:
    profile = _profile(
        [{"itemHash": HELM, "itemInstanceId": "i1"}],
        {
            "stats": {"data": {"i1": {"stats": {str(H): {"value": 30}}}}},
            "instances": {"data": {"i1": {"energy": {"energyCapacity": 10}, "gearTier": 0}}},
            "sockets": {"data": {"i1": {"sockets": [{"plugHash": HEALTH_MOD}]}}},
        },
    )
    [p] = armor_pieces_from_profile(profile, _manifest(), "titan")
    assert p.gear_tier == 0
    assert p.tuning_trades == () and not p.tuning_balanced
