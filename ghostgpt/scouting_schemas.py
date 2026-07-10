"""Structured response contracts for the activity-lookup (player-scouting) tools.

CLAUDE.md: the deterministic layer owns the typed data contracts; the LLM only
orchestrates. These Pydantic v2 models are exactly that contract — the JSON an
activity lookup returns to its caller, and what the UI renders its raid / PvP /
Nightfall / etc. components from.

Every model carries a human-readable ``summary`` (Ghost-voice prose) alongside the
structured fields, so a consumer can either render the prose directly or drive its
own UI from the data. A ``kind`` discriminator lets a frontend switch on the payload
type and pick the right component without guessing.

Success payloads are one model per lookup. Anything that isn't a successful report —
a private account, no matches on record, an unresolved player, "scout first" — is a
single :class:`LookupNotice` with ``ok=False`` and a machine-readable ``status``, so
report models stay fully populated on success and a client has one consistent shape
to handle for the "no data" cases.
"""

from typing import Literal

from pydantic import BaseModel, Field

# Tool names whose output is a structured activity-lookup payload. The agent
# surfaces these verbatim as its final answer (see ghostgpt.agent), instead of
# letting the LLM re-narrate them. Kept here so both the tool layer and the graph
# can import it without a circular dependency.
ACTIVITY_LOOKUP_TOOLS: frozenset[str] = frozenset({
    "scout_players",
    "analyze_player",
    "rank_players",
    "raid_report",
    "dungeon_report",
    "trials_report",
    "crucible_report",
    "competitive_report",
    "iron_banner_report",
    "gambit_report",
    "nightfall_report",
    "activity_report",
    "weekly_report",
})


# Why a lookup returned a notice instead of a report. Lets a client react
# programmatically (re-prompt, hide a panel, ...) rather than parsing prose.
NoticeStatus = Literal[
    "no_characters",      # the signed-in account has no characters
    "no_activity",        # no recent (matching) activity to scout
    "empty_roster",       # the activity had no readable participants
    "needs_scout",        # ask the user to scout a roster first
    "needs_activity_arg", # a specific raid/dungeon name is required
    "unknown_activity",   # the named activity isn't a known raid or dungeon
    "player_unresolved",  # couldn't match the player to anyone / look them up
    "private_account",    # the player's profile is private
    "no_record",          # resolved fine, but has no record for this lookup
]


class LookupResponse(BaseModel):
    """Base for every activity-lookup payload: an ``ok`` success flag and the
    natural-language ``summary``. Subclasses add a ``kind`` discriminator and the
    structured fields the UI renders."""

    ok: bool = True
    summary: str


class LookupNotice(LookupResponse):
    """A non-success outcome for any lookup (no data, private, unresolved, ...).
    ``tool`` records which lookup produced it; ``status`` says why."""

    kind: Literal["notice"] = "notice"
    ok: Literal[False] = False
    tool: str
    status: NoticeStatus


# ── Shared sub-models ─────────────────────────────────────────────────────────


class ScoutParticipant(BaseModel):
    """One player in a scouted roster (mirrors scouting.Participant), with a
    1-based ``position`` so a client can offer "analyze the second player"."""

    position: int
    bungie_name: str
    character_class: str = ""
    membership_id: str = ""
    membership_type: int = 0
    kills: int = 0
    deaths: int = 0
    assists: int = 0
    completed: bool = False


# Whether an activity's fastest *full* (start-to-finish) clear is known. "verified"
# → fastest_seconds is set; "checkpoint_only" → checked, but every completion was a
# checkpoint join; "unchecked" → not resolved (no full-clear time attempted).
FullClearStatus = Literal["verified", "checkpoint_only", "unchecked"]


class ClearEntry(BaseModel):
    """One activity family's clear record in a raid/dungeon/nightfall report.
    `conquest_clears` is the current-era (GM/Ultimate Conquest) portion of `clears`
    — populated for nightfall entries only, 0 elsewhere."""

    name: str
    clears: int
    fastest_seconds: int | None = None
    fastest_display: str | None = None  # "h:mm:ss" / "m:ss", when verified
    full_clear: FullClearStatus = "unchecked"
    conquest_clears: int = 0


class RankingEntry(BaseModel):
    """One ranked player in a roster comparison. ``detail`` is the ranked-mode
    stat line the UI shows ("916 raids · 1,268 dungeons", "1.49 K/D · 56% wins");
    ``rating`` is the mode's tier label when it has one ("" hidden). The numeric
    fields are populated for experience-based rankings (raid/dungeon/default)
    and 0/None for mode-specific ones (Trials/Crucible/Gambit/GM)."""

    rank: int
    bungie_name: str
    rating: str = ""
    detail: str = ""
    raid_clears: int = 0
    dungeon_clears: int = 0
    total_activities: int = 0
    pvp_kd: float | None = None  # None when the player has no PvP record


class NightfallScore(BaseModel):
    """A legacy (pre–Edge of Fate) per-strike Nightfall high score."""

    strike: str
    score: int


# ── Per-lookup success payloads ────────────────────────────────────────────────


class ScoutResponse(LookupResponse):
    """scout_players — the roster from the user's most recent (matching) activity."""

    kind: Literal["scout"] = "scout"
    activity_id: str
    activity_name: str
    mode_label: str
    period: str  # ISO 8601 UTC
    from_fireteam_request: bool = False
    participants: list[ScoutParticipant] = Field(default_factory=list)


class PlayerAnalysisResponse(LookupResponse):
    """analyze_player — an all-round experience summary for one player."""

    kind: Literal["player_analysis"] = "player_analysis"
    bungie_name: str
    rating: str
    raid_clears: int
    dungeon_clears: int
    total_activities: int
    pvp_kd: float | None = None
    # Set only when the caller asked about a specific activity's clear count.
    activity: str | None = None
    activity_clears: int | None = None


class PlayerRankingResponse(LookupResponse):
    """rank_players — the whole roster compared/ranked on the dimension the
    roster was playing (``ranked_by``): raiding for a raid roster, Trials skill
    for a Trials roster, and so on; overall endgame experience otherwise."""

    kind: Literal["player_ranking"] = "player_ranking"
    activity_name: str
    ranked_by: str = "endgame experience"
    entries: list[RankingEntry] = Field(default_factory=list)


class ClearReportResponse(LookupResponse):
    """raid_report / dungeon_report — a raid.report-style per-activity breakdown.
    ``activity_kind`` distinguishes the two; ``kind`` mirrors the producing tool."""

    kind: Literal["raid_report", "dungeon_report"]
    activity_kind: Literal["raid", "dungeon"]
    bungie_name: str
    total_clears: int
    verified: bool = False
    entries: list[ClearEntry] = Field(default_factory=list)


class TrialsResponse(LookupResponse):
    """trials_report — lifetime Trials of Osiris performance + skill rating."""

    kind: Literal["trials_report"] = "trials_report"
    bungie_name: str
    matches: int
    wins: int
    win_rate: float
    kills: int
    deaths: int
    assists: int
    kd: float
    rating: str
    flawless: int | None = None  # None when the Metrics component is private


class CrucibleResponse(LookupResponse):
    """crucible_report — lifetime base Crucible (all PvP) performance.
    ``guardian_kills`` is the headline figure shown to the user: the career
    "Opponents Defeated" metric when available, else final-blow ``kills``."""

    kind: Literal["crucible_report"] = "crucible_report"
    bungie_name: str
    matches: int
    wins: int
    win_rate: float
    kd: float
    kda: float
    kills: int
    deaths: int
    assists: int
    guardian_kills: int
    opponents_defeated: int | None = None  # career metric; None when private


class PvPModeResponse(LookupResponse):
    """competitive_report / iron_banner_report — a single-playlist lifetime PvP
    report. Same shape for both; ``kind`` mirrors the producing tool."""

    kind: Literal["competitive_report", "iron_banner_report"]
    bungie_name: str
    matches: int
    wins: int
    losses: int
    win_rate: float
    kd: float
    kda: float
    kills: int
    deaths: int
    assists: int


class GambitResponse(LookupResponse):
    """gambit_report — lifetime Gambit performance. No single K/D by design:
    mob (PvE) kills and invasion (Guardian) kills are kept distinct."""

    kind: Literal["gambit_report"] = "gambit_report"
    bungie_name: str
    matches: int
    wins: int
    losses: int
    win_rate: float
    invasion_kills: int
    mob_kills: int
    deaths: int
    assists: int
    motes_deposited: int
    motes_denied: int
    primeval_damage: int
    invasions: int       # 0 / omitted-from-prose on older accounts
    blockers_sent: int   # 0 / omitted-from-prose on older accounts


class NightfallResponse(LookupResponse):
    """nightfall_report — Grandmaster endgame record: GM-and-above clears combined
    across every era (GM Nightfalls, GM Conquests, Ultimate Conquests), split into
    ``legacy_clears`` (pre–Edge of Fate Nightfalls) + ``conquest_clears`` (current
    Portal era), the per-activity breakdown, and best legacy per-strike scores."""

    kind: Literal["nightfall_report"] = "nightfall_report"
    bungie_name: str
    gm_clears: int
    legacy_clears: int = 0    # pre–Edge of Fate GM Nightfall portion
    conquest_clears: int = 0  # current-era GM & Ultimate Conquest portion
    top_entries: list[ClearEntry] = Field(default_factory=list)
    best_scores: list[NightfallScore] = Field(default_factory=list)


class WeeklyModifierInfo(BaseModel):
    """One live modifier on a weekly activity ("Arc Surge", "25% bonus...")."""

    name: str
    description: str = ""


class WeeklyTierInfo(BaseModel):
    """One difficulty of a weekly activity and its modifiers."""

    label: str  # "Standard", "Master", "Expert", "Grandmaster", ...
    modifiers: list[WeeklyModifierInfo] = Field(default_factory=list)


class WeeklyActivityInfo(BaseModel):
    """One raid/dungeon as it stands this week. ``featured`` = it's this week's
    rotator: a version of it carries the weekly challenge objective. (Master
    availability alone is NOT the signal — non-featured rotators can have Master
    up too.)"""

    name: str
    kind: Literal["raid", "dungeon"]
    featured: bool = False
    tiers: list[WeeklyTierInfo] = Field(default_factory=list)


class WeeklyResponse(LookupResponse):
    """weekly_report — this week's content: featured raids/dungeons and the
    Nightfall tiers with their live modifiers (Surges/Threats/Champions/Banes).
    No pinnacle list: The Edge of Fate retired weekly pinnacle rewards (gear
    tiers come from Portal difficulty), and the summary says so."""

    kind: Literal["weekly_report"] = "weekly_report"
    raids: list[WeeklyActivityInfo] = Field(default_factory=list)
    dungeons: list[WeeklyActivityInfo] = Field(default_factory=list)
    nightfalls: list[WeeklyTierInfo] = Field(default_factory=list)


class ActivityResponse(LookupResponse):
    """activity_report — clears + fastest full clear for ONE named raid or dungeon."""

    kind: Literal["activity_report"] = "activity_report"
    bungie_name: str
    activity: str
    activity_kind: Literal["raid", "dungeon"]
    clears: int
    fastest_seconds: int | None = None
    fastest_display: str | None = None
    full_clear: FullClearStatus = "unchecked"
