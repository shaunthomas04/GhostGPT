/** Canned replies for local-dev mode (see auth.ts) — lets the chat UI render
 * EVERY lookup-card kind with no backend and no Bungie auth. Keyword-routed so
 * typing "weekly", "raid", "activity", ... previews each card; anything else
 * echoes as plain Ghost prose listing the keywords. Only reachable under
 * `vite dev`. One sample per payload kind in scouting_schemas.py — when a new
 * kind ships, add its sample + route here so the gallery stays complete. */

import { AgentError } from "./api";
import type { ChatResponse, ClearEntry, LookupPayload } from "./types";

const clear = (over: Partial<ClearEntry> & { name: string; clears: number }): ClearEntry => ({
  fastest_seconds: null,
  fastest_display: null,
  full_clear: "unchecked",
  conquest_clears: 0,
  ...over,
});

const SAMPLES: Record<string, LookupPayload> = {
  // ── scout_players ── roster card
  scout: {
    kind: "scout",
    ok: true,
    summary: "",
    activity_id: "1",
    activity_name: "Vault of Glass: Master",
    mode_label: "Raid",
    period: "2026-07-05T06:13:27Z",
    from_fireteam_request: true,
    participants: [
      { position: 1, bungie_name: "vault_goblin#1337", character_class: "Titan", membership_id: "1", membership_type: 3, kills: 0, deaths: 0, assists: 0, completed: true },
      { position: 2, bungie_name: "Solstyce#4211", character_class: "Titan", membership_id: "2", membership_type: 3, kills: 0, deaths: 0, assists: 0, completed: true },
      { position: 3, bungie_name: "Kestrel#2027", character_class: "Hunter", membership_id: "3", membership_type: 3, kills: 0, deaths: 0, assists: 0, completed: true },
    ],
  },

  // ── analyze_player ── all-round profile card (with optional per-activity count)
  analysis: {
    kind: "player_analysis",
    ok: true,
    summary: "",
    bungie_name: "Solstyce#4211",
    rating: "Expert",
    raid_clears: 916,
    dungeon_clears: 1268,
    total_activities: 34124,
    pvp_kd: 1.64,
    activity: "King's Fall",
    activity_clears: 87,
  },

  // ── rank_players ── mode-aware comparison card (raid roster → raiding)
  ranking: {
    kind: "player_ranking",
    ok: true,
    summary: "",
    activity_name: "Vault of Glass: Master",
    ranked_by: "raiding experience",
    entries: [
      { rank: 1, bungie_name: "Solstyce#4211", rating: "Expert", detail: "916 raids · 1,268 dungeons · 34,124 activities · PvP K/D 1.64", raid_clears: 916, dungeon_clears: 1268, total_activities: 34124, pvp_kd: 1.64 },
      { rank: 2, bungie_name: "Toastcrust#7777", rating: "Expert", detail: "406 raids · 220 dungeons · 12,780 activities · PvP K/D 1.02", raid_clears: 406, dungeon_clears: 220, total_activities: 12780, pvp_kd: 1.02 },
      { rank: 3, bungie_name: "vault_goblin#1337", rating: "Expert", detail: "185 raids · 231 dungeons · 9,021 activities · PvP K/D 0.78", raid_clears: 185, dungeon_clears: 231, total_activities: 9021, pvp_kd: 0.78 },
      { rank: 4, bungie_name: "Nyxblade#0451", rating: "Experienced", detail: "23 raids · 41 dungeons · 4,110 activities", raid_clears: 23, dungeon_clears: 41, total_activities: 4110, pvp_kd: null },
    ],
  },

  // ── rank_players, Trials roster ── same card ranked by Trials skill
  ranktrials: {
    kind: "player_ranking",
    ok: true,
    summary: "",
    activity_name: "The Dead Cliffs",
    ranked_by: "Trials of Osiris performance",
    entries: [
      { rank: 1, bungie_name: "Kestrel#2027", rating: "Above average", detail: "1.49 K/D · 56% wins · 412 matches", raid_clears: 0, dungeon_clears: 0, total_activities: 0, pvp_kd: null },
      { rank: 2, bungie_name: "Solstyce#4211", rating: "Average", detail: "1.02 K/D · 49% wins · 233 matches", raid_clears: 0, dungeon_clears: 0, total_activities: 0, pvp_kd: null },
      { rank: 3, bungie_name: "vault_goblin#1337", rating: "Below average", detail: "0.49 K/D · 20% wins · 134 matches", raid_clears: 0, dungeon_clears: 0, total_activities: 0, pvp_kd: null },
      { rank: 4, bungie_name: "Nyxblade#0451", rating: "", detail: "no Trials record", raid_clears: 0, dungeon_clears: 0, total_activities: 0, pvp_kd: null },
    ],
  },

  // ── raid_report ── ALL raids card (verified fastest + checkpoint-only rows)
  raid: {
    kind: "raid_report",
    ok: true,
    summary: "",
    activity_kind: "raid",
    bungie_name: "vault_goblin#1337",
    total_clears: 185,
    verified: true,
    entries: [
      clear({ name: "Deep Stone Crypt", clears: 68, full_clear: "checkpoint_only" }),
      clear({ name: "Vault of Glass", clears: 35, fastest_seconds: 2128, fastest_display: "35:28", full_clear: "verified" }),
      clear({ name: "Last Wish", clears: 5, fastest_seconds: 5682, fastest_display: "1:34:42", full_clear: "verified" }),
      clear({ name: "King's Fall", clears: 1 }),
    ],
  },

  // ── dungeon_report ── ALL dungeons card (same shape, dungeon labeling)
  dungeon: {
    kind: "dungeon_report",
    ok: true,
    summary: "",
    activity_kind: "dungeon",
    bungie_name: "vault_goblin#1337",
    total_clears: 231,
    verified: true,
    entries: [
      clear({ name: "Vesper's Host", clears: 61, full_clear: "checkpoint_only" }),
      clear({ name: "Prophecy", clears: 13, fastest_seconds: 1473, fastest_display: "24:33", full_clear: "verified" }),
      clear({ name: "Warlord's Ruin", clears: 5, fastest_seconds: 2581, fastest_display: "43:01", full_clear: "verified" }),
      clear({ name: "Pit of Heresy", clears: 2 }),
    ],
  },

  // ── activity_report ── ONE named raid/dungeon card
  activity: {
    kind: "activity_report",
    ok: true,
    summary: "",
    bungie_name: "vault_goblin#1337",
    activity: "Vault of Glass",
    activity_kind: "raid",
    clears: 35,
    fastest_seconds: 2128,
    fastest_display: "35:28",
    full_clear: "verified",
  },

  // ── activity_report, checkpoint-only variant ── shows the caveat note
  checkpoint: {
    kind: "activity_report",
    ok: true,
    summary: "",
    bungie_name: "vault_goblin#1337",
    activity: "Deep Stone Crypt",
    activity_kind: "raid",
    clears: 68,
    fastest_seconds: null,
    fastest_display: null,
    full_clear: "checkpoint_only",
  },

  // ── nightfall_report ── GM card with legacy/current era split
  nightfall: {
    kind: "nightfall_report",
    ok: true,
    summary: "",
    bungie_name: "Solstyce#4211",
    gm_clears: 955,
    legacy_clears: 935,
    conquest_clears: 20,
    top_entries: [
      clear({ name: "Grandmaster Nightfall", clears: 710 }),
      clear({ name: "The Insight Terminus", clears: 68 }),
      clear({ name: "The Lightblade", clears: 22, conquest_clears: 3 }),
      clear({ name: "Heliostat", clears: 2, conquest_clears: 2 }),
    ],
    best_scores: [
      { strike: "The Scarlet Keep", score: 628150 },
      { strike: "Proving Grounds", score: 538957 },
      { strike: "Exodus Crash", score: 433641 },
    ],
  },

  // ── trials_report ──
  trials: {
    kind: "trials_report",
    ok: true,
    summary: "",
    bungie_name: "Kestrel#2027",
    matches: 412,
    wins: 231,
    win_rate: 0.561,
    kills: 2510,
    deaths: 1690,
    assists: 810,
    kd: 1.49,
    rating: "Above average",
    flawless: 7,
  },

  // ── crucible_report ── all-PvP card with Guardian kills headline
  crucible: {
    kind: "crucible_report",
    ok: true,
    summary: "",
    bungie_name: "vault_goblin#1337",
    matches: 1019,
    wins: 393,
    win_rate: 0.386,
    kd: 0.78,
    kda: 1.09,
    kills: 9209,
    deaths: 11855,
    assists: 3349,
    guardian_kills: 14558,
    opponents_defeated: 14558,
  },

  // ── competitive_report ──
  comp: {
    kind: "competitive_report",
    ok: true,
    summary: "",
    bungie_name: "vault_goblin#1337",
    matches: 74,
    wins: 26,
    losses: 48,
    win_rate: 0.351,
    kd: 0.8,
    kda: 0.95,
    kills: 565,
    deaths: 703,
    assists: 200,
  },

  // ── iron_banner_report ──
  banner: {
    kind: "iron_banner_report",
    ok: true,
    summary: "",
    bungie_name: "vault_goblin#1337",
    matches: 44,
    wins: 15,
    losses: 29,
    win_rate: 0.341,
    kd: 0.88,
    kda: 1.05,
    kills: 333,
    deaths: 378,
    assists: 126,
  },

  // ── gambit_report ──
  gambit: {
    kind: "gambit_report",
    ok: true,
    summary: "",
    bungie_name: "vault_goblin#1337",
    matches: 403,
    wins: 179,
    losses: 224,
    win_rate: 0.444,
    invasion_kills: 1240,
    mob_kills: 10799,
    deaths: 2100,
    assists: 900,
    motes_deposited: 7679,
    motes_denied: 1806,
    primeval_damage: 19033362,
    invasions: 630,
    blockers_sent: 408,
  },

  // ── weekly_report ── featured rotators + nightfall burn chips
  weekly: {
    kind: "weekly_report",
    ok: true,
    summary: "",
    raids: [
      {
        name: "Salvation's Edge",
        kind: "raid",
        featured: true,
        tiers: [
          { label: "Standard", modifiers: [] },
          {
            label: "Master",
            modifiers: [
              { name: "Shielded Foes", description: "Solar and Void shields." },
              { name: "Champion Foes", description: "Barrier, Overload, and Unstoppable Champions." },
              { name: "Overcharged Fusion Rifle", description: "25% bonus to Fusion Rifle damage." },
              { name: "Arc Surge", description: "25% bonus to outgoing Arc damage." },
              { name: "Stasis Surge", description: "25% bonus to outgoing Stasis damage." },
            ],
          },
        ],
      },
      {
        name: "Vow of the Disciple",
        kind: "raid",
        featured: true,
        tiers: [
          {
            label: "Master",
            modifiers: [
              { name: "Arc Surge", description: "25% bonus to outgoing Arc damage." },
              { name: "Champion Foes", description: "Overload and Unstoppable Champions." },
            ],
          },
        ],
      },
      { name: "King's Fall", kind: "raid", featured: false, tiers: [{ label: "Standard", modifiers: [] }] },
      { name: "Root of Nightmares", kind: "raid", featured: false, tiers: [{ label: "Standard", modifiers: [] }, { label: "Master", modifiers: [] }] },
    ],
    dungeons: [
      {
        name: "Vesper's Host",
        kind: "dungeon",
        featured: true,
        tiers: [
          {
            label: "Master",
            modifiers: [
              { name: "Stasis Threat", description: "25% increase to incoming Stasis damage." },
              { name: "Arc Surge", description: "25% bonus to outgoing Arc damage." },
            ],
          },
        ],
      },
      { name: "Prophecy", kind: "dungeon", featured: false, tiers: [{ label: "Standard", modifiers: [] }] },
    ],
    nightfalls: [
      {
        label: "Expert",
        modifiers: [
          { name: "Void Threat", description: "25% increase to incoming Void damage." },
          { name: "Arc Surge", description: "25% bonus to outgoing Arc damage." },
          { name: "Randomized Banes", description: "Combatants are granted random Banes." },
          { name: "Equipment Locked", description: "You cannot change equipment." },
        ],
      },
      {
        label: "Grandmaster",
        modifiers: [
          { name: "Extinguish", description: "Wipe and restart." },
          { name: "Limited Revives", description: "Limited fireteam revives." },
          { name: "Void Threat", description: "25% increase to incoming Void damage." },
          { name: "Champion Foes", description: "Barrier and Unstoppable Champions." },
        ],
      },
    ],
  },

  // ── LookupNotice ── the non-success shape every tool can return
  notice: {
    kind: "notice",
    ok: false,
    summary: "I couldn't match 'xyzzy' to anyone in the roster. Give me their full Bungie name (Guardian#1234) and I'll look them up.",
    tool: "analyze_player",
    status: "player_unresolved",
  },
};

// Order matters: more specific words first ("comp"/"banner" before "crucible|pvp",
// "dungeon" before "raid", "checkpoint" before "activity").
const ROUTES: [RegExp, string][] = [
  [/week|featured|burn|surge|modifier/i, "weekly"],
  [/nightfall|grandmaster|\bgm\b/i, "nightfall"],
  [/checkpoint/i, "checkpoint"],
  [/activity|single|one raid/i, "activity"],
  [/dungeon/i, "dungeon"],
  [/raid/i, "raid"],
  [/rank ?trials/i, "ranktrials"],
  [/trials/i, "trials"],
  [/comp|ranked/i, "comp"],
  [/banner|\bib\b/i, "banner"],
  [/crucible|pvp/i, "crucible"],
  [/gambit/i, "gambit"],
  [/rank/i, "ranking"],
  [/analy|profile/i, "analysis"],
  [/scout|fireteam|who/i, "scout"],
  [/notice|unknown/i, "notice"],
];

const KEYWORDS =
  '"weekly", "raid", "dungeon", "activity", "checkpoint", "nightfall", "trials", ' +
  '"crucible", "comp", "banner", "gambit", "scout", "analysis", "rank", "rank trials", "notice", ' +
  '"multi" (several cards at once), "error"';

const delay = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Keyword-routed canned reply. "error" previews the error+retry bubble;
 * "multi" previews a several-cards-in-one-turn answer. */
export async function devReply(message: string): Promise<ChatResponse> {
  await delay(600); // let the thinking state show
  if (/error/i.test(message)) {
    throw new AgentError("Simulated failure, Guardian — this is what an error looks like.");
  }
  if (/multi|all cards|gallery/i.test(message)) {
    return {
      reply: "Dev mode — a multi-card turn (scout + report in one answer).",
      tool_calls: ["dev_scout", "dev_ranking", "dev_nightfall"],
      lookups: [SAMPLES.scout, SAMPLES.ranking, SAMPLES.nightfall],
    };
  }
  const hit = ROUTES.find(([re]) => re.test(message));
  if (hit) {
    return {
      reply: "Dev mode — sample data, not your account.",
      tool_calls: [`dev_${hit[1]}`],
      lookups: [SAMPLES[hit[1]]],
    };
  }
  return {
    reply: `Dev mode: no backend here. You said: "${message}". Try ${KEYWORDS} to preview each card.`,
    tool_calls: [],
  };
}
