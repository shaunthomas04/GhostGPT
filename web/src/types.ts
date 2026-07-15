export interface BungieAuth {
  access_token: string;
  membership_type: number;
  membership_id: string;
  display_name?: string;
  /** Epoch seconds when access_token dies (server pre-shaves 60s of skew).
   * Absent on old/dev payloads — treated as never-expiring. */
  expires_at?: number;
  /** Long-lived (~90 days) token traded via /auth/refresh for a fresh payload.
   * Absent when the Bungie app is a public client — expiry then means re-login. */
  refresh_token?: string;
  refresh_expires_at?: number;
}

export interface ChatResponse {
  reply: string;
  tool_calls: string[];
  /** Structured activity-lookup payload(s) the UI renders as cards. The backend
   * sends these on their own channel; `reply` is Ghost's natural-language take. */
  lookups?: LookupPayload[];
}

export interface ChatMessage {
  id: string;
  role: "user" | "ghost";
  text: string;
  tools?: string[];
  error?: boolean;
  retry?: string;
  /** Structured activity-lookup payload(s) parsed from `reply`, when present. */
  lookups?: LookupPayload[];
}

// ── Activity-lookup payloads ──────────────────────────────────────────────────
// Mirrors ghostgpt/scouting_schemas.py. The agent returns one of these (or a JSON
// array of them) as its reply for a player-scouting lookup; the UI renders a
// component per `kind`. Every payload carries `ok` and a human-readable `summary`.

export type FullClearStatus = "verified" | "checkpoint_only" | "unchecked";

export interface ScoutParticipant {
  position: number;
  bungie_name: string;
  character_class: string;
  membership_id: string;
  membership_type: number;
  kills: number;
  deaths: number;
  assists: number;
  completed: boolean;
}

export interface ClearEntry {
  name: string;
  clears: number;
  fastest_seconds: number | null;
  fastest_display: string | null;
  full_clear: FullClearStatus;
  /** Current-era (GM/Ultimate Conquest) portion of `clears` — nightfall entries only. */
  conquest_clears: number;
}

export interface RankingEntry {
  rank: number;
  bungie_name: string;
  /** Tier label when the ranked mode has one ("" hidden). */
  rating: string;
  /** Ranked-mode stat line ("916 raids · 1,268 dungeons", "1.49 K/D · 56% wins"). */
  detail: string;
  raid_clears: number;
  dungeon_clears: number;
  total_activities: number;
  pvp_kd: number | null;
}

export interface NightfallScore {
  strike: string;
  score: number;
}

interface LookupBase {
  ok: boolean;
  summary: string;
}

export interface ScoutResponse extends LookupBase {
  kind: "scout";
  activity_id: string;
  activity_name: string;
  mode_label: string;
  period: string;
  from_fireteam_request: boolean;
  participants: ScoutParticipant[];
}

export interface PlayerAnalysisResponse extends LookupBase {
  kind: "player_analysis";
  bungie_name: string;
  rating: string;
  raid_clears: number;
  dungeon_clears: number;
  total_activities: number;
  pvp_kd: number | null;
  activity: string | null;
  activity_clears: number | null;
}

export interface PlayerRankingResponse extends LookupBase {
  kind: "player_ranking";
  activity_name: string;
  /** The dimension the roster is ranked on — what they were playing
   * ("raiding experience", "Trials of Osiris performance", ...). */
  ranked_by: string;
  entries: RankingEntry[];
}

export interface ClearReportResponse extends LookupBase {
  kind: "raid_report" | "dungeon_report";
  activity_kind: "raid" | "dungeon";
  bungie_name: string;
  total_clears: number;
  verified: boolean;
  entries: ClearEntry[];
}

export interface TrialsResponse extends LookupBase {
  kind: "trials_report";
  bungie_name: string;
  matches: number;
  wins: number;
  win_rate: number;
  kills: number;
  deaths: number;
  assists: number;
  kd: number;
  rating: string;
  flawless: number | null;
}

export interface CrucibleResponse extends LookupBase {
  kind: "crucible_report";
  bungie_name: string;
  matches: number;
  wins: number;
  win_rate: number;
  kd: number;
  kda: number;
  kills: number;
  deaths: number;
  assists: number;
  guardian_kills: number;
  opponents_defeated: number | null;
}

export interface PvPModeResponse extends LookupBase {
  kind: "competitive_report" | "iron_banner_report";
  bungie_name: string;
  matches: number;
  wins: number;
  losses: number;
  win_rate: number;
  kd: number;
  kda: number;
  kills: number;
  deaths: number;
  assists: number;
}

export interface GambitResponse extends LookupBase {
  kind: "gambit_report";
  bungie_name: string;
  matches: number;
  wins: number;
  losses: number;
  win_rate: number;
  invasion_kills: number;
  mob_kills: number;
  deaths: number;
  assists: number;
  motes_deposited: number;
  motes_denied: number;
  primeval_damage: number;
  invasions: number;
  blockers_sent: number;
}

export interface NightfallResponse extends LookupBase {
  kind: "nightfall_report";
  bungie_name: string;
  gm_clears: number;
  /** Pre–Edge of Fate GM Nightfall portion of gm_clears. */
  legacy_clears: number;
  /** Current-era GM & Ultimate Conquest portion of gm_clears. */
  conquest_clears: number;
  top_entries: ClearEntry[];
  best_scores: NightfallScore[];
}

export interface ActivityResponse extends LookupBase {
  kind: "activity_report";
  bungie_name: string;
  activity: string;
  activity_kind: "raid" | "dungeon";
  clears: number;
  fastest_seconds: number | null;
  fastest_display: string | null;
  full_clear: FullClearStatus;
}

export interface WeeklyModifierInfo {
  name: string;
  description: string;
}

export interface WeeklyTierInfo {
  label: string; // "Standard", "Master", "Expert", "Grandmaster", ...
  modifiers: WeeklyModifierInfo[];
}

export interface WeeklyActivityInfo {
  name: string;
  kind: "raid" | "dungeon";
  /** This week's rotator — its weekly challenge objective is active. */
  featured: boolean;
  tiers: WeeklyTierInfo[];
}

export interface WeeklyResponse extends LookupBase {
  kind: "weekly_report";
  raids: WeeklyActivityInfo[];
  dungeons: WeeklyActivityInfo[];
  nightfalls: WeeklyTierInfo[];
}

export interface LookupNotice extends LookupBase {
  kind: "notice";
  ok: false;
  tool: string;
  status: string;
}

export type LookupPayload =
  | ScoutResponse
  | PlayerAnalysisResponse
  | PlayerRankingResponse
  | ClearReportResponse
  | TrialsResponse
  | CrucibleResponse
  | PvPModeResponse
  | GambitResponse
  | NightfallResponse
  | ActivityResponse
  | WeeklyResponse
  | LookupNotice;

export type LookupKind = LookupPayload["kind"];
