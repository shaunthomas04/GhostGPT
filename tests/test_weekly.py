"""Weekly-content parsing (ghostgpt.weekly) + the weekly_report tool.

Pure and offline: synthetic profile payloads shaped exactly like Bungie's
components 204 (characterActivities) and 1200 (profileStringVariables), with
manifest lookups stubbed. Shapes verified against a live probe 2026-07-07.
"""

import json
from typing import Any

from ghostgpt.weekly import (
    available_activities,
    highlight_modifiers,
    parse_weekly,
    resolve_string_vars,
    string_vars,
)

# ── Fixtures ──────────────────────────────────────────────────────────────────

# Activity hashes
VOW_STANDARD, VOW_MASTER = 101, 102
CROTA_STANDARD = 201
RON_STANDARD, RON_MASTER = 111, 112  # Master up, but NOT featured (no challenge)
DUALITY_STANDARD, DUALITY_MASTER = 301, 302
NF_EXPERT, NF_GRANDMASTER, NF_CUSTOMIZE = 401, 402, 403

ACTIVITY_NAMES = {
    VOW_STANDARD: "Vow of the Disciple: Standard",
    VOW_MASTER: "Vow of the Disciple: Master",
    CROTA_STANDARD: "Crota's End: Standard",
    RON_STANDARD: "Root of Nightmares: Standard",
    RON_MASTER: "Root of Nightmares: Master",
    DUALITY_STANDARD: "Duality: Standard",
    DUALITY_MASTER: "Duality: Master",
    NF_EXPERT: "Nightfall: Expert",
    NF_GRANDMASTER: "Nightfall: Grandmaster",
    NF_CUSTOMIZE: "Nightfall: Customize",
}

RAID_GROUPS = {
    "Vow of the Disciple": {VOW_STANDARD, VOW_MASTER},
    "Crota's End": {CROTA_STANDARD},
    "Root of Nightmares": {RON_STANDARD, RON_MASTER},
}
DUNGEON_GROUPS = {"Duality": {DUALITY_STANDARD, DUALITY_MASTER}}

# The weekly challenge objective marker (shape mirrors Bungie's `challenges` array).
_CHALLENGE = [{"objective": {"objectiveHash": 1, "complete": False}}]

# Modifier hashes
ARC_SURGE, ARC_THREAT, OVERCHARGE, CHAMPS, CHALLENGE, UNNAMED, BANES = 1, 2, 3, 4, 5, 6, 7

MODIFIERS = {
    ARC_SURGE: ("Arc Surge", "{var:900}% bonus to outgoing Arc damage."),
    ARC_THREAT: ("Arc Threat", "{var:900}% increase to incoming Arc damage."),
    OVERCHARGE: ("Overcharged Fusion Rifle", "{var:901}% bonus to Fusion Rifle damage."),
    CHAMPS: ("Champion Foes", "You will face Overload and Unstoppable Champions."),
    CHALLENGE: ("Swift Destruction Challenge", '"Vow" raid challenge modes.'),
    UNNAMED: ("", ""),
    BANES: ("Randomized Banes", "Combatants wield unpredictable powers."),
}


def _profile() -> dict[str, Any]:
    def act(h: int, mods: list[int], challenged: bool = False) -> dict[str, Any]:
        entry: dict[str, Any] = {"activityHash": h, "modifierHashes": mods}
        if challenged:
            entry["challenges"] = _CHALLENGE
        return entry

    return {
        "characterActivities": {"data": {"char-1": {"availableActivities": [
            act(VOW_STANDARD, [UNNAMED, CHALLENGE], challenged=True),
            act(VOW_MASTER, [ARC_SURGE, OVERCHARGE, CHAMPS, CHAMPS, CHALLENGE], challenged=True),
            act(CROTA_STANDARD, [UNNAMED]),
            # Master is up but there's no weekly challenge → NOT featured.
            act(RON_STANDARD, []),
            act(RON_MASTER, [ARC_SURGE, CHAMPS]),
            act(DUALITY_STANDARD, [], challenged=True),
            act(DUALITY_MASTER, [ARC_SURGE, CHAMPS]),
            act(NF_EXPERT, [ARC_THREAT, ARC_SURGE, BANES, CHAMPS]),
            act(NF_GRANDMASTER, [ARC_SURGE, CHAMPS]),
            act(NF_CUSTOMIZE, [ARC_SURGE]),  # mirror of the fixed tiers — skipped
        ]}}},
        "profileStringVariables": {"data": {"integerValuesByHash": {"900": 25, "901": 25}}},
    }


def _parse(profile: dict[str, Any] | None = None):
    return parse_weekly(
        profile if profile is not None else _profile(),
        RAID_GROUPS,
        DUNGEON_GROUPS,
        lambda h: MODIFIERS.get(h, ("", "")),
        lambda h: ACTIVITY_NAMES.get(h, f"[{h}]"),
    )


# ── Pure helpers ─────────────────────────────────────────────────────────────


def test_resolve_string_vars_substitutes_and_defaults() -> None:
    svars = {"900": 25}
    assert resolve_string_vars("{var:900}% bonus", svars) == "25% bonus"
    assert resolve_string_vars("{var:999}% bonus", svars) == "?% bonus"
    assert resolve_string_vars("no vars here", svars) == "no vars here"


def test_string_vars_and_available_activities_read_components() -> None:
    profile = _profile()
    assert string_vars(profile)["900"] == 25
    available = available_activities(profile)
    assert available[VOW_MASTER].modifier_hashes == [
        ARC_SURGE, OVERCHARGE, CHAMPS, CHAMPS, CHALLENGE,
    ]
    assert available[VOW_MASTER].has_challenge is True
    assert available[RON_MASTER].has_challenge is False
    assert string_vars({}) == {} and available_activities({}) == {}


# ── parse_weekly ─────────────────────────────────────────────────────────────


def test_featured_detected_by_weekly_challenge_not_master() -> None:
    content = _parse()
    by_name = {a.name: a for a in content.raids}
    assert by_name["Vow of the Disciple"].featured is True
    assert by_name["Crota's End"].featured is False
    # The live-verified distinction: Master up WITHOUT a weekly challenge is not
    # featured (Root of Nightmares' real state the week this was built).
    ron = by_name["Root of Nightmares"]
    assert ron.featured is False
    assert any(t.label == "Master" for t in ron.tiers)
    # Featured sorts first.
    assert content.raids[0].name == "Vow of the Disciple"
    assert content.dungeons[0].name == "Duality" and content.dungeons[0].featured


def test_modifiers_resolved_deduped_and_filtered() -> None:
    content = _parse()
    vow = content.raids[0]
    master = next(t for t in vow.tiers if t.label == "Master")
    names = [m.name for m in master.modifiers]
    # Unnamed and "... Challenge" entries dropped; duplicate Champion Foes deduped.
    assert names == ["Arc Surge", "Overcharged Fusion Rifle", "Champion Foes"]
    surge = master.modifiers[0]
    assert surge.description == "25% bonus to outgoing Arc damage."


def test_nightfall_tiers_ordered_and_customize_skipped() -> None:
    content = _parse()
    labels = [t.label for t in content.nightfalls]
    assert labels == ["Expert", "Grandmaster"]  # Customize mirror excluded
    expert = content.nightfalls[0]
    assert [m.name for m in expert.modifiers] == [
        "Arc Threat", "Arc Surge", "Randomized Banes", "Champion Foes",
    ]
    assert expert.modifiers[0].description == "25% increase to incoming Arc damage."


def test_highlight_modifiers_keeps_burns_only() -> None:
    content = _parse()
    expert = content.nightfalls[0]
    names = [m.name for m in highlight_modifiers(expert.modifiers)]
    assert names == ["Arc Threat", "Arc Surge", "Randomized Banes", "Champion Foes"]


def test_parse_weekly_empty_profile_is_empty() -> None:
    content = _parse({})
    assert content.raids == [] and content.dungeons == [] and content.nightfalls == []


# ── weekly_report tool ───────────────────────────────────────────────────────


class StubWeeklyManifest:
    """Manifest stub speaking this file's fixture tables."""

    def raid_groups(self) -> dict[str, set[int]]:
        return RAID_GROUPS

    def dungeon_groups(self) -> dict[str, set[int]]:
        return DUNGEON_GROUPS

    def modifier_display(self, h: int) -> tuple[str, str]:
        return MODIFIERS.get(h, ("", ""))

    def activity_name(self, h: int) -> str:
        return ACTIVITY_NAMES.get(h, f"[{h}]")


def _weekly_tools(profile: dict[str, Any] | None) -> dict[str, Any]:
    from ghostgpt.inventory import SessionContext
    from ghostgpt.tools import create_tools
    from tests.test_scouting import StubScoutService

    service = StubScoutService(
        profile_by_member={"self": profile} if profile is not None else {}
    )
    ctx = SessionContext(
        service=service,  # type: ignore[arg-type]
        manifest=StubWeeklyManifest(),  # type: ignore[arg-type]
        membership_type=3,
        membership_id="self",
    )
    return {t.name: t for t in create_tools(ctx)}


async def test_weekly_report_tool_summarizes_and_structures() -> None:
    tools = _weekly_tools(_profile())

    result = await tools["weekly_report"].ainvoke({})
    data = json.loads(result)

    assert data["kind"] == "weekly_report" and data["ok"] is True
    raids = {a["name"]: a for a in data["raids"]}
    assert raids["Vow of the Disciple"]["featured"] is True
    assert raids["Root of Nightmares"]["featured"] is False  # Master up ≠ featured
    assert data["dungeons"][0]["name"] == "Duality"
    assert [t["label"] for t in data["nightfalls"]] == ["Expert", "Grandmaster"]

    summary = data["summary"]
    assert "Vow of the Disciple [FEATURED this week]" in summary
    assert "Root of Nightmares [Standard/Master]" in summary
    assert "Arc Threat (25% increase to incoming Arc damage)" in summary
    assert "retired in The Edge of Fate" in summary  # the pinnacle note


async def test_weekly_report_tool_notices_when_profile_unreadable() -> None:
    tools = _weekly_tools(None)  # no profile data for "self"

    data = json.loads(await tools["weekly_report"].ainvoke({}))
    assert data["ok"] is False and data["status"] == "no_record"
