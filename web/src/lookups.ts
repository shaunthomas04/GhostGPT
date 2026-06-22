import type { LookupKind, LookupPayload } from "./types";

// The kinds the backend's scouting_schemas can emit. A reply only renders as a
// component when its parsed `kind` is one of these.
const LOOKUP_KINDS: ReadonlySet<string> = new Set<LookupKind>([
  "scout",
  "player_analysis",
  "player_ranking",
  "raid_report",
  "dungeon_report",
  "trials_report",
  "crucible_report",
  "competitive_report",
  "iron_banner_report",
  "gambit_report",
  "nightfall_report",
  "activity_report",
  "notice",
]);

function isLookup(value: unknown): value is LookupPayload {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof (value as { kind?: unknown }).kind === "string" &&
    LOOKUP_KINDS.has((value as { kind: string }).kind)
  );
}

/**
 * Detect structured activity-lookup payload(s) in an agent reply. The agent
 * returns a single payload object, or a JSON array of them for a comparison
 * (e.g. "compare roach and tavian"). Returns null for plain-prose replies, so the
 * caller falls back to rendering the text as a normal chat bubble.
 */
export function parseLookups(reply: string): LookupPayload[] | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(reply);
  } catch {
    return null;
  }
  if (Array.isArray(parsed)) {
    const lookups = parsed.filter(isLookup);
    return lookups.length > 0 ? lookups : null;
  }
  return isLookup(parsed) ? [parsed] : null;
}
