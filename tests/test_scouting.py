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
    count_activity_completions,
    is_fireteam_request,
    parse_experience,
    parse_pgcr,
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
        }

    def activity_name(self, activity_hash: int) -> str:
        return self._activities.get(activity_hash, f"[{activity_hash}]")

    def find_activities(self, term: str) -> list[tuple[int, str]]:
        needle = term.strip().casefold()
        return [(h, n) for h, n in self._activities.items() if needle in n.casefold()]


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
    ) -> None:
        self._activities = activities if activities is not None else [
            {"period": "2026-06-16T20:00:00Z", "activityDetails": {"instanceId": "act-1"}}
        ]
        self._pgcr = pgcr if pgcr is not None else _pgcr()
        self._stats = stats_by_member or {}
        self._profile = profile_by_member or {}
        self._aggregates = aggregates or {}
        self.history_calls: list[tuple[str, int]] = []
        self.stats_calls: list[str] = []

    async def get_activity_history(
        self, mt: int, mid: str, character_id: str, mode: int = 0, count: int = 10, page: int = 0
    ) -> dict[str, Any]:
        self.history_calls.append((character_id, mode))
        return {"activities": self._activities}

    async def get_post_game_carnage_report(self, activity_id: str) -> dict[str, Any]:
        return self._pgcr

    async def get_historical_stats_for_account(self, mt: int, mid: str) -> dict[str, Any]:
        self.stats_calls.append(mid)
        return self._stats.get(mid, _stats())

    async def get_profile(self, mt: int, mid: str, components: list[int]) -> dict[str, Any]:
        return self._profile.get(mid, {})

    async def get_aggregate_activity_stats(self, mt: int, mid: str, character_id: str) -> dict[str, Any]:
        return self._aggregates.get((mid, character_id), {"activities": []})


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


async def test_analyze_player_without_scout_asks_to_scout_first() -> None:
    service = StubScoutService()
    tools = _tools(service)

    result = await tools["analyze_player"].ainvoke({"player": "first"})

    assert "scout" in result.lower()
