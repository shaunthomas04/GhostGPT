"""Tests for the Player Scouting capability.

Two layers, both network-free:
  * pure functions in `ghostgpt.scouting` (mode resolution, PGCR parsing, rating);
  * the scout_players / analyze_player / rank_players tools driven by a stub
    BungieService and a stub manifest (CLAUDE.md: all external calls mockable).
"""

from typing import Any

from ghostgpt.inventory import CharacterInfo, SessionContext
from ghostgpt.scouting import (
    RATING_BEGINNER,
    RATING_EXPERIENCED,
    RATING_EXPERT,
    RATING_INTERMEDIATE,
    best_membership,
    build_clear_report,
    collect_cleared_instances,
    count_activity_completions,
    is_fireteam_request,
    parse_bungie_name,
    parse_experience,
    parse_pgcr,
    pgcr_duration_seconds,
    pgcr_is_full_clear,
    rate_experience,
    resolve_mode,
)
from ghostgpt.tools import create_tools

# ── Fixtures / stubs ─────────────────────────────────────────────────────────


class StubScoutManifest:
    def __init__(self) -> None:
        self._activities = {
            9001: "Salvation's Edge",
            9002: "Salvation's Edge: Master",
            7001: "King's Fall",
            8001: "Vault of Glass",
            8002: "Vault of Glass: Master",
        }
        self._raids = {
            "Salvation's Edge": {9001, 9002},
            "King's Fall": {7001},
            "Vault of Glass": {8001, 8002},
        }
        self._dungeons = {
            "Prophecy": {6001},
            "Ghosts of the Deep": {6002, 6003},
        }
        self._activities.update({6001: "Prophecy", 6002: "Ghosts of the Deep", 6003: "Ghosts of the Deep: Master"})

    def activity_name(self, activity_hash: int) -> str:
        return self._activities.get(activity_hash, f"[{activity_hash}]")

    def find_activities(self, term: str) -> list[tuple[int, str]]:
        needle = term.strip().casefold()
        return [(h, n) for h, n in self._activities.items() if needle in n.casefold()]

    def raid_groups(self) -> dict[str, set[int]]:
        return self._raids

    def dungeon_groups(self) -> dict[str, set[int]]:
        return self._dungeons


def _leaf(value: Any) -> dict[str, Any]:
    return {"basic": {"value": value}}


def _entry(
    name: str, code: int, membership_id: str, char_class: str = "Warlock"
) -> dict[str, Any]:
    return {
        "characterId": f"char-{membership_id}",
        "player": {
            "characterClass": char_class,
            "destinyUserInfo": {
                "membershipId": membership_id,
                "membershipType": 3,
                "bungieGlobalDisplayName": name,
                "bungieGlobalDisplayNameCode": code,
            },
        },
        "values": {
            "kills": _leaf(10),
            "deaths": _leaf(2),
            "assists": _leaf(5),
            "completed": _leaf(1.0),
        },
    }


def _pgcr(reference_id: int = 9001) -> dict[str, Any]:
    return {
        "period": "2026-06-16T20:00:00Z",
        "activityDetails": {"referenceId": reference_id, "instanceId": "act-1", "mode": 4},
        "entries": [
            _entry("Ace", 1, "p1"),
            _entry("Bex", 2, "p2", char_class="Titan"),
            _entry("Ace", 1, "p1"),  # rejoin → must dedupe to one roster slot
            _entry("Cy", 3, "p3", char_class="Hunter"),
        ],
    }


def _stats(raid: int = 0, dungeon: int = 0, pve: int = 0, pvp: int = 0, kd: float = 0.0) -> dict[str, Any]:
    return {
        "mergedAllCharacters": {
            "results": {
                "raid": {"allTime": {"activitiesCleared": _leaf(raid)}},
                "dungeon": {"allTime": {"activitiesCleared": _leaf(dungeon)}},
                "allPvE": {"allTime": {"activitiesEntered": _leaf(pve)}},
                "allPvP": {"allTime": {"activitiesEntered": _leaf(pvp), "killsDeathsRatio": _leaf(kd)}},
            }
        }
    }


class StubScoutService:
    def __init__(
        self,
        activities: list[dict[str, Any]] | None = None,
        pgcr: dict[str, Any] | None = None,
        stats_by_member: dict[str, dict[str, Any]] | None = None,
        profile_by_member: dict[str, dict[str, Any]] | None = None,
        aggregates: dict[tuple[str, str], dict[str, Any]] | None = None,
        search_results: dict[str, list[dict[str, Any]]] | None = None,
        history_by_member: dict[str, list[dict[str, Any]]] | None = None,
        pgcr_by_id: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._activities = activities if activities is not None else [
            {"period": "2026-06-16T20:00:00Z", "activityDetails": {"instanceId": "act-1"}}
        ]
        self._pgcr = pgcr if pgcr is not None else _pgcr()
        self._stats = stats_by_member or {}
        self._profile = profile_by_member or {}
        self._aggregates = aggregates or {}
        self._search = search_results or {}
        self._history_by_member = history_by_member or {}
        self._pgcr_by_id = pgcr_by_id or {}
        self.history_calls: list[tuple[str, int]] = []
        self.stats_calls: list[str] = []

    async def get_activity_history(
        self, mt: int, mid: str, character_id: str, mode: int = 0, count: int = 10, page: int = 0
    ) -> dict[str, Any]:
        self.history_calls.append((character_id, mode))
        if page > 0:
            return {"activities": []}
        return {"activities": self._history_by_member.get(mid, self._activities)}

    async def get_post_game_carnage_report(self, activity_id: str) -> dict[str, Any]:
        return self._pgcr_by_id.get(activity_id, self._pgcr)

    async def get_historical_stats_for_account(self, mt: int, mid: str) -> dict[str, Any]:
        self.stats_calls.append(mid)
        return self._stats.get(mid, _stats())

    async def get_profile(self, mt: int, mid: str, components: list[int]) -> dict[str, Any]:
        return self._profile.get(mid, {})

    async def get_aggregate_activity_stats(self, mt: int, mid: str, character_id: str) -> dict[str, Any]:
        return self._aggregates.get((mid, character_id), {"activities": []})

    async def search_player_by_bungie_name(self, name: str, code: int) -> list[dict[str, Any]]:
        return self._search.get(f"{name}#{code}", [])


def _ctx(service: StubScoutService) -> SessionContext:
    ctx = SessionContext(
        service=service,  # type: ignore[arg-type]
        manifest=StubScoutManifest(),  # type: ignore[arg-type]
        membership_type=3,
        membership_id="self",
    )
    ctx.characters = {"c1": CharacterInfo("c1", "warlock", 2000, "2026-06-16T19:00:00Z")}
    ctx.active_character_id = "c1"
    return ctx


def _tools(service: StubScoutService) -> dict[str, Any]:
    return {t.name: t for t in create_tools(_ctx_holder(service))}


# create_tools closes over ctx, so keep a reference the tests can inspect.
_LAST_CTX: dict[str, SessionContext] = {}


def _ctx_holder(service: StubScoutService) -> SessionContext:
    ctx = _ctx(service)
    _LAST_CTX["ctx"] = ctx
    return ctx


# ── Pure functions ───────────────────────────────────────────────────────────


def test_resolve_mode_keywords_and_fallback() -> None:
    assert resolve_mode("raid") == (4, "Raid")
    assert resolve_mode("Trials") == (84, "Trials of Osiris")
    assert resolve_mode("crucible") == (5, "Crucible")
    assert resolve_mode("dungeon") == (82, "Dungeon")
    assert resolve_mode("") == (0, "activity")
    assert resolve_mode("fireteam") == (0, "activity")
    assert resolve_mode("something weird") == (0, "activity")


def test_is_fireteam_request() -> None:
    assert is_fireteam_request("fireteam")
    assert is_fireteam_request("Squad")  # casefold, exact term match
    assert not is_fireteam_request("raid")
    assert not is_fireteam_request("")


def test_rate_experience_tiers() -> None:
    assert rate_experience(0, 0, 0) == RATING_BEGINNER
    assert rate_experience(5, 0, 0) == RATING_INTERMEDIATE
    assert rate_experience(25, 0, 0) == RATING_EXPERIENCED
    assert rate_experience(80, 5, 1000) == RATING_EXPERT


def test_parse_pgcr_dedupes_and_builds_names() -> None:
    roster = parse_pgcr(_pgcr(), "act-1", "Raid", StubScoutManifest())  # type: ignore[arg-type]
    assert roster.activity_name == "Salvation's Edge"
    assert [p.bungie_name for p in roster.participants] == ["Ace#0001", "Bex#0002", "Cy#0003"]
    assert roster.participants[0].character_class == "Warlock"
    assert roster.participants[0].completed is True


def test_parse_experience_reads_merged_results() -> None:
    exp = parse_experience(_stats(raid=30, dungeon=10, pve=500, pvp=200, kd=1.37), "Ace#0001", "p1")
    assert exp.raid_clears == 30
    assert exp.dungeon_clears == 10
    assert exp.total_activities == 700
    assert exp.pvp_kd == 1.37
    assert exp.rating == RATING_EXPERIENCED


def test_parse_experience_no_pvp_record() -> None:
    exp = parse_experience(_stats(raid=1), "Ace#0001", "p1")
    assert exp.pvp_kd is None


def test_count_activity_completions_sums_matching_hashes() -> None:
    aggregates = [
        {"activities": [{"activityHash": 7001, "values": {"activityCompletions": _leaf(3)}}]},
        {"activities": [{"activityHash": 7001, "values": {"activityCompletions": _leaf(4)}}]},
    ]
    assert count_activity_completions(aggregates, {7001}) == 7
    assert count_activity_completions(aggregates, {9999}) == 0


def test_parse_bungie_name() -> None:
    assert parse_bungie_name("Slizzy#1876") == ("Slizzy", 1876)
    assert parse_bungie_name("  Cool Guardian#42 ") == ("Cool Guardian", 42)
    assert parse_bungie_name("Slizzy") is None
    assert parse_bungie_name("no code#") is None


def test_best_membership_prefers_cross_save_primary() -> None:
    results = [
        {"membershipId": "111", "membershipType": 1, "crossSaveOverride": 3},
        {"membershipId": "222", "membershipType": 3, "crossSaveOverride": 3},
    ]
    assert best_membership(results)["membershipId"] == "222"
    assert best_membership([]) is None
    assert best_membership([{"membershipId": ""}]) is None


def test_build_clear_report_groups_versions_and_counts_completions() -> None:
    groups = {"Vault of Glass": {8001, 8002}, "King's Fall": {7001}}
    aggregates = [
        {"activities": [
            {"activityHash": 8001, "values": {"activityCompletions": _leaf(2)}},
            {"activityHash": 7001, "values": {"activityCompletions": _leaf(5)}},
        ]},
        {"activities": [
            {"activityHash": 8002, "values": {"activityCompletions": _leaf(3)}},
        ]},
    ]
    report = build_clear_report(aggregates, groups, "DeCaps#7424")

    assert report.total_clears == 10
    assert report.verified is False
    vog = report.entries[0]  # 5 clears, ahead of King's Fall's 5 by insertion order
    assert vog.name == "Vault of Glass"
    assert vog.clears == 5  # 2 (normal) + 3 (master)
    # Fastest is NOT taken from the aggregate stat — it's resolved later via PGCRs.
    assert vog.fastest_seconds is None
    assert vog.full_clears_checked is False


def test_collect_cleared_instances_keeps_completed_only() -> None:
    groups = {"Vault of Glass": {8001}, "King's Fall": {7001}}
    pages = [{"activities": [
        {"activityDetails": {"referenceId": 8001, "instanceId": "i1"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1320)}},
        {"activityDetails": {"referenceId": 8001, "instanceId": "i2"},
         "values": {"completed": _leaf(0.0), "activityDurationSeconds": _leaf(200)}},  # not completed
        {"activityDetails": {"referenceId": 999, "instanceId": "i3"},
         "values": {"completed": _leaf(1.0)}},  # not in the groups
    ]}]
    instances = collect_cleared_instances(pages, groups)

    assert len(instances) == 1
    assert instances[0].instance_id == "i1"
    assert instances[0].activity == "Vault of Glass"
    assert instances[0].duration_seconds == 1320


def test_pgcr_full_clear_and_duration() -> None:
    full = {"activityWasStartedFromBeginning": True,
            "entries": [{"values": {"activityDurationSeconds": _leaf(1320)}}]}
    checkpoint = {"activityWasStartedFromBeginning": False, "entries": []}
    assert pgcr_is_full_clear(full) is True
    assert pgcr_is_full_clear(checkpoint) is False
    assert pgcr_duration_seconds(full) == 1320
    assert pgcr_duration_seconds(checkpoint) == 0


# ── Tools ────────────────────────────────────────────────────────────────────


async def test_scout_players_lists_roster() -> None:
    service = StubScoutService()
    tools = _tools(service)

    result = await tools["scout_players"].ainvoke({"activity_type": ""})

    assert "Salvation's Edge" in result
    assert "Ace#0001" in result and "Bex#0002" in result and "Cy#0003" in result
    ctx = _LAST_CTX["ctx"]
    assert ctx.last_scout is not None
    assert len(ctx.last_scout.participants) == 3


async def test_scout_players_fireteam_fallback_message() -> None:
    service = StubScoutService()
    tools = _tools(service)

    result = await tools["scout_players"].ainvoke({"activity_type": "fireteam"})

    assert "can't access your live fireteam" in result.lower()
    assert "Salvation's Edge" in result


async def test_scout_players_requests_the_right_mode() -> None:
    service = StubScoutService()
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})

    assert ("c1", 4) in service.history_calls


async def test_analyze_player_by_position_and_caches() -> None:
    service = StubScoutService(stats_by_member={"p2": _stats(raid=10, pve=300)})
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "second"})

    assert "Bex#0002" in result
    assert "Raid clears: 10" in result
    assert RATING_INTERMEDIATE in result

    # A repeat analysis of the same player must reuse the cache (no second fetch).
    await tools["analyze_player"].ainvoke({"player": "2"})
    assert service.stats_calls.count("p2") == 1


async def test_rank_players_orders_by_raid_clears() -> None:
    service = StubScoutService(
        stats_by_member={
            "p1": _stats(raid=80, pve=2000),
            "p2": _stats(raid=10, pve=300),
            "p3": _stats(raid=40, pve=900),
        }
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["rank_players"].ainvoke({})

    lines = [ln for ln in result.splitlines() if ln.strip().startswith(("1.", "2.", "3."))]
    assert "Ace#0001" in lines[0] and RATING_EXPERT in lines[0]
    assert "Cy#0003" in lines[1]
    assert "Bex#0002" in lines[2]


async def test_analyze_player_specific_activity_clears() -> None:
    service = StubScoutService(
        profile_by_member={"p1": {"characters": {"data": {"char-p1": {}}}}},
        aggregates={
            ("p1", "char-p1"): {
                "activities": [{"activityHash": 7001, "values": {"activityCompletions": _leaf(12)}}]
            }
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "first", "activity": "King's Fall"})

    assert "King's Fall clears: 12" in result


async def test_raid_report_tool_counts_completions_as_clears() -> None:
    # No history provided → completions count as clears, but no full clear can be
    # verified, so each raid is annotated as checkpoint-only.
    service = StubScoutService(
        profile_by_member={"p1": {"characters": {"data": {"char-p1": {}}}}},
        aggregates={
            ("p1", "char-p1"): {"activities": [
                {"activityHash": 8001, "values": {"activityCompletions": _leaf(4)}},
                {"activityHash": 7001, "values": {"activityCompletions": _leaf(1)}},
            ]}
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "first"})

    assert "Total clears (final-encounter completions): 5" in result
    assert "Vault of Glass: 4 clears" in result
    assert "King's Fall: 1 clears" in result
    assert "no full clear" in result


async def test_raid_report_verifies_fastest_full_clear_via_pgcr() -> None:
    # Slizzy completed Vault of Glass twice — a 7-min checkpoint and a 22-min full
    # clear — and King's Fall once (checkpoint only). Fastest must be the FULL clear.
    history = {"px": [
        {"activityDetails": {"referenceId": 8001, "instanceId": "vog-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(420)}},
        {"activityDetails": {"referenceId": 8002, "instanceId": "vog-full"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1320)}},
        {"activityDetails": {"referenceId": 7001, "instanceId": "kf-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(300)}},
    ]}
    pgcrs = {
        "vog-cp": {"activityWasStartedFromBeginning": False,
                   "entries": [{"values": {"activityDurationSeconds": _leaf(420)}}]},
        "vog-full": {"activityWasStartedFromBeginning": True,
                     "entries": [{"values": {"activityDurationSeconds": _leaf(1320)}}]},
        "kf-cp": {"activityWasStartedFromBeginning": False,
                  "entries": [{"values": {"activityDurationSeconds": _leaf(300)}}]},
    }
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 8001, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 8002, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 7001, "values": {"activityCompletions": _leaf(1)}},
        ]}},
        history_by_member=history,
        pgcr_by_id=pgcrs,
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "Slizzy#1876"})

    # Fastest is the 22:00 full clear, NOT the 7:00 checkpoint.
    assert "Vault of Glass: 2 clears — fastest full clear 22:00" in result
    assert "King's Fall: 1 clears — no full clear (checkpoint completions only)" in result


async def test_dungeon_report_mirrors_raid_report() -> None:
    # Same workflow for dungeons (mode 82): completions count as clears, fastest is
    # a verified full clear. Ghosts of the Deep: a checkpoint + a 19:30 full clear.
    history = {"px": [
        {"activityDetails": {"referenceId": 6002, "instanceId": "gotd-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(360)}},
        {"activityDetails": {"referenceId": 6003, "instanceId": "gotd-full"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(1170)}},
        {"activityDetails": {"referenceId": 6001, "instanceId": "proph-cp"},
         "values": {"completed": _leaf(1.0), "activityDurationSeconds": _leaf(200)}},
    ]}
    pgcrs = {
        "gotd-cp": {"activityWasStartedFromBeginning": False,
                    "entries": [{"values": {"activityDurationSeconds": _leaf(360)}}]},
        "gotd-full": {"activityWasStartedFromBeginning": True,
                      "entries": [{"values": {"activityDurationSeconds": _leaf(1170)}}]},
        "proph-cp": {"activityWasStartedFromBeginning": False,
                     "entries": [{"values": {"activityDurationSeconds": _leaf(200)}}]},
    }
    service = StubScoutService(
        search_results={"Slizzy#1876": [{
            "membershipId": "px", "membershipType": 3,
            "bungieGlobalDisplayName": "Slizzy", "bungieGlobalDisplayNameCode": 1876,
        }]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={("px", "char-px"): {"activities": [
            {"activityHash": 6002, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 6003, "values": {"activityCompletions": _leaf(1)}},
            {"activityHash": 6001, "values": {"activityCompletions": _leaf(1)}},
        ]}},
        history_by_member=history,
        pgcr_by_id=pgcrs,
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["dungeon_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Dungeon Report" in result
    assert "Ghosts of the Deep: 2 clears — fastest full clear 19:30" in result
    assert "Prophecy: 1 clears — no full clear (checkpoint completions only)" in result


async def test_analyze_player_uses_aggregate_when_merged_raid_is_zero() -> None:
    # Reproduces the live bug: Bungie's merged "raid" stat reports 0, but the
    # aggregate activity stats show real clears. analyze_player must use the latter.
    service = StubScoutService(
        stats_by_member={"p1": _stats(raid=0, pve=600)},
        profile_by_member={"p1": {"characters": {"data": {"char-p1": {}}}}},
        aggregates={
            ("p1", "char-p1"): {"activities": [
                {"activityHash": 8001, "values": {"activityCompletions": _leaf(7)}},
            ]}
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "first"})

    assert "Raid clears: 7" in result


async def test_analyze_player_without_scout_asks_to_scout_first() -> None:
    service = StubScoutService()
    tools = _tools(service)

    result = await tools["analyze_player"].ainvoke({"player": "first"})

    assert "scout" in result.lower()


async def test_raid_report_direct_bungie_name_lookup_when_not_in_roster() -> None:
    # Slizzy#1876 isn't in the scouted roster, but a full Bungie name → API lookup.
    service = StubScoutService(
        search_results={"Slizzy#1876": [
            {
                "membershipId": "px",
                "membershipType": 3,
                "bungieGlobalDisplayName": "Slizzy",
                "bungieGlobalDisplayNameCode": 1876,
            }
        ]},
        profile_by_member={"px": {"characters": {"data": {"char-px": {}}}}},
        aggregates={
            ("px", "char-px"): {"activities": [
                {"activityHash": 8001, "values": {"activityCompletions": _leaf(3)}},
            ]}
        },
    )
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "Slizzy#1876"})

    assert "Slizzy#1876" in result
    assert "Vault of Glass: 3" in result


async def test_raid_report_unknown_bungie_name_reports_not_found() -> None:
    service = StubScoutService(search_results={})  # search returns nothing
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["raid_report"].ainvoke({"player": "Ghost#0000"})

    assert "couldn't find" in result.lower()


async def test_analyze_unknown_name_without_code_lists_roster() -> None:
    service = StubScoutService()
    tools = _tools(service)

    await tools["scout_players"].ainvoke({"activity_type": "raid"})
    result = await tools["analyze_player"].ainvoke({"player": "randomguy"})

    assert "couldn't match" in result.lower()
    assert "Ace#0001" in result  # roster listed so the user can pick
