# GhostGPT — Project Knowledge Base

This file is the single source of truth for architectural decisions, coding standards, and project philosophy. Every future conversation should treat this as the authoritative reference.

---

## Project Identity

GhostGPT is an AI-powered Destiny 2 assistant that feels like having a personal Ghost. It understands a player's inventory and can manage equipment through natural language.

Example interactions:
- "Build me a Grandmaster Arc Titan."
- "Move Gjallarhorn to my Titan."
- "Show duplicate weapons."
- "Optimize for 100 health and 100 grenade."
- "What's the god roll for Fatebringer?"
- "Equip my best PvP setup."
- "Build around Hazardous Propulsion."

### Feature Status (updated 2026-07-20)

| Feature | Status |
|---|---|
| God Roll Analysis (light.gg link lookup) | ✅ COMPLETE |
| Stat Optimizer (`optimize_stats`) | ✅ COMPLETE |
| Inventory Management (search/list/transfer/postmaster) | 🚧 IN PROGRESS — remaining: basic character management. Full build generation & fashion generation are EXTERNAL models (separate repo, integrated here when trained — decision 2026-07-11) |
| Weekly Content Report (`weekly_report`) | ✅ COMPLETE (2026-07-08) — featured raids/dungeons + Nightfall tiers with live modifiers (Surges/Threats/Overcharged/Champions/Banes, `{var:N}` resolved via component 1200). FEATURED = an activity version carries the weekly `challenges` objective (component 204) — verified against community trackers 2026-07-08; Master availability is NOT the signal (several rotators keep Master up in off weeks). Current-expansion content (Desert Perpetual, Equilibrium) has its challenge always active, so it always shows featured. Weekly pinnacle rewards were RETIRED in The Edge of Fate (verified: character milestones carry no pinnacle reward categories) — the report says so instead of inventing a list. New raids/dungeons Bungie ships without mode tags must be added to `_KNOWN_RAIDS`/`_KNOWN_DUNGEONS` in manifest.py (The Desert Perpetual was untagged) |
| Activity Reports (player scouting) | ✅ COMPLETE (2026-07-07) — GM tracking verified live across all eras (Ordeal GMs, named GM Nightfalls, GM Conquests — Conquest clears confirmed landing on the ": Customize" hashes). Ultimate Conquests (the Portal tier above GM) FOLD INTO the GM clear total (product decision 2026-07-07); Expert/Master Conquests stay excluded; reports show the legacy vs current-era split. Known limits (inherent): fastest-full-clear scan is budgeted (25 PGCRs per activity, shortest-first), so heavy checkpoint farmers can show "no full clear"; Iron Banner/per-playlist totals can diverge from third-party trackers |

The public README dropped its per-feature status table and detailed feature notes
(2026-07-20, in favor of a short gamer-facing "what it can do right now" list plus a
"Coming soon" callout for the external build/fashion-generation models) — this table
here remains the detailed, dated source of truth. When a feature's state changes,
update it here and, if the change is significant enough for a public audience, reflect
it in the README's "About" section too.

### Deployment (Docker primary 2026-07-10/11; Firebase re-supported 2026-07-14)

**The FastAPI app (`backend/`) is the primary backend.** The Docker image
(`Dockerfile`) is backend-only — frontends are deliberately separate (there
will be several UIs; any of them talks to the server's HTTP API, cross-origin
via `CORS_ORIGIN` or same-origin by volume-mounting a built SPA at
`/app/web/dist`). No compose file: a single service is just a saved
`docker run` — the canonical run line lives in `backend/README.md`, along with
the whole self-hosting story (own Bungie app, TLS for OAuth, single-worker
constraint).

**Firebase (`functions/` + Hosting) is a SUPPORTED OPTIONAL deployment**
(owner decision 2026-07-14, superseding the 2026-07-11 deprecation) — it runs
the owner's live PoC. Setup guide: `functions/README.md`. Non-obvious design
facts, all learned the hard way:
- Firebase Hosting rewrites hard-cap responses at ~60s (unraisable), so the
  frontend POSTs chat straight to the `chat` function's run.app URL
  (`VITE_CHAT_URL` at build time); `chat` runs at the gen2 max (3600s), 2 GB,
  CORS on (tokens ride in the body, never cookies), `max_instances=3`.
- Login persists: OAuth is server-side (`authlogin`/`authcallback`), the SPA
  keeps the payload in localStorage, and `authrefresh` (shared
  `refresh_tokens` in agent_service) renews it — requires a Confidential
  Bungie app.
- Cold starts skip the manifest download via a bundled seed
  (`functions/manifest_seed/`, ~3.5 MB of parsed caches, refreshed from
  `~/.ghostgpt/manifest` by `sync_package.sh` at every deploy). The seed is
  version-checked against Bungie's live manifest — never hard-pin it.
  **`functions/manifest_seed/` is tracked in git (2026-08-03 decision)**, unlike
  the vendored `functions/ghostgpt/` mirror — a gitignored seed only exists if
  whoever runs `firebase deploy` happens to have a populated local
  `~/.ghostgpt/manifest` cache, so a fresh clone or a CI deploy would silently
  fall back to the full ~150 MB live download on every cold start. Committing
  it guarantees the fast path everywhere. Refresh it (`sync_package.sh` +
  commit the diff) when Bungie ships a real manifest update — the version
  check means a stale committed seed is never wrong, just occasionally slower
  once until refreshed.

Both surfaces share their agent-access logic via `ghostgpt/agent_service.py` —
new HTTP-facing behavior goes THERE, never in just one surface.

### Game status (recorded 2026-07-14)

Destiny 2 received its FINAL content update ("Monument of Triumph") on
2026-06-09 and is in maintenance mode — servers stay up, no new content. The
manifest is near-frozen but NOT fully frozen: maintenance hotfixes still bump
it (a version dated 2026-06-29 shipped after the final update), so keep every
manifest version check. Sandbox/meta reasoning is now essentially historical.

### Repo Layout Note

`functions/ghostgpt/` (mirror of `ghostgpt/`) is GENERATED at deploy time by
`functions/sync_package.sh` (the `predeploy` hook in `firebase.json`) and is
gitignored — `ghostgpt/` at the repo root is the single source of truth;
never edit the vendored copy. `functions/manifest_seed/` is also refreshed by
that same script but, unlike the mirror, IS tracked in git — see the Firebase
deployment section above.

`FEATURES.md` (the old working-checklist doc) and the root-level architecture
diagram PNG were removed 2026-07-20 as pre-public-release cleanup — their
content is superseded by this file (status/roadmap) and the README (public
feature summary); don't recreate them.

### Stat System (Armor 3.0 — current sandbox)

The game uses the Armor 3.0 system introduced in The Edge of Fate (July 2025).
The six stats are **weapons, health, class, grenade, super, melee** (0–200 each;
no tiers — every point counts, enhanced effects unlock past 100). Armor rolls
three stats via archetypes (Brawler, Gunner, Specialist, Grenadier, Paragon,
Bulwark); masterworking adds +5 to each unrolled stat; Tier 5 gear has a tuning
socket (move 5 points between stats). Legacy artifice armor (gearTier 0, pre-
Edge-of-Fate) technically survived the transition with its own +3 socket, but
the build engine no longer considers it (see the Stat Optimizer section below)
— owner decision 2026-08-03: real players are on Tier 4/5 gear by now, and the
mechanic added meaningful engine complexity for shrinking real-world benefit.
All sandbox constants live in `build_engine/stat_calculator.py`.

---

## Core Architectural Principle — THE MOST IMPORTANT RULE

**The LLM is NOT the build optimizer.**

This is the foundational constraint that all architecture decisions flow from.

### LLM Responsibilities
- Understand user intent
- Gather requirements through conversation
- Select build strategy (activity type, meta context, sandbox reasoning)
- Choose subclasses, aspects, and fragments
- Choose weapon archetypes and champion coverage
- Explain recommendations in plain language
- Orchestrate workflows by calling structured tools
- Generate `BuildRequest` objects for the engine

### Deterministic Build Engine Responsibilities
- Enumerate all valid armor combinations
- Calculate stat distributions
- Apply masterwork bonuses
- Apply gear-tier tuning mods
- Apply mod costs and energy limits
- Enforce mod constraints (e.g., no duplicate combat mods)
- Score and rank candidate builds
- Produce reproducible results given the same input

### Architecture Pattern
```
User
→ LLM Agent (intent, strategy, explanation)
→ Structured BuildRequest
→ Deterministic Build Engine
→ Ranked Build Results
→ LLM Explanation Layer
```

**Never allow the LLM to directly perform stat optimization or arithmetic over armor combinations.**

---

## Technology Stack

| Layer | Technology |
|---|---|
| Backend language | Python |
| API framework | FastAPI |
| Agent orchestration | LangGraph |
| LLM abstraction | LangChain |
| Data validation | Pydantic v2 |
| Persistence | File-based (JSONL audit log, on-disk manifest cache, in-process session state) — **no database, by owner decision 2026-07-11** |
| Frontend | React + TypeScript |
| Auth | Bungie OAuth 2.0 |
| Containerization | Docker / Docker Compose |

---

## LangGraph Philosophy

GhostGPT uses LangGraph as its primary orchestration layer. Do not reduce this to a simple ReAct loop.

Use explicit, named graph nodes:

| Node | Responsibility |
|---|---|
| `intent_analysis` | Parse and classify user intent |
| `inventory_retrieval` | Fetch character + vault inventory |
| `character_retrieval` | Fetch character stats and equipment |
| `build_request_generation` | Produce a typed `BuildRequest` from LLM reasoning |
| `build_optimization` | Run deterministic engine over inventory |
| `recommendation_generation` | LLM explains ranked results |
| `equipment_transfer` | Execute Bungie API transfer calls |

Graph state must be strongly typed using Pydantic models. Favor deterministic workflows over autonomous loops. Only introduce autonomous loops when the task genuinely requires iterative discovery.

---

## Bungie API Principles

### Read Operations Supported
- Characters (class, stats, subclass)
- Inventory (equipped + unequipped)
- Vault
- Weapons (perks, rolls, masterworks)
- Armor (stats, energy, masterworks)
- Stats and stat breakpoints
- Perks and perk trees
- Subclass configuration

### Write Operations Supported
- Transfer items (character ↔ vault, character ↔ character)
- Equip a set of items (Bungie `EquipItems` — equips a full set in one batched call)

**Loadouts are intentionally OUT OF SCOPE (product decision, 2026-07-04).** GhostGPT
must never create, save, snapshot, or apply Bungie loadouts. Do not add loadout
features, tools, or docs — equipping happens only as the direct result of a
build/stat optimization. The agent's system prompt (`ghostgpt/agent.py`) and the web
UI's greeting/nameplate copy previously still listed "loadouts" as an in-scope topic —
a wording bug that contradicted this decision, fixed 2026-07-20. If you touch either
file again, don't reintroduce the word in a way that implies loadout support.

### Bungie API Constraints
- **Cannot delete or dismantle items.** This is an intentional Bungie limitation.
- **Equip as a SET, not piece by piece.** The stat optimizer equips its result via
  Bungie's `EquipItems` (batched whole-set equip), after transferring the pieces onto
  the guardian — see `optimize_stats` and `BungieService.equip_items`. The agent still
  must not equip a single arbitrary item on a user's whim;
  equips happen as the deliberate result of a build/optimization. Socketing stat mods is
  NOT available via the API, so the optimizer equips the armor and tells the user which
  mods to socket manually.
- **Item components are join-only (verified live 2026-07-04):** `GetProfile` fills
  `itemComponents` (sockets, stats, …) only for items enumerated by an inventory
  component (102/201/205) in the SAME request. A sockets-only read returns EMPTY data —
  this once made the optimizer's reconcile step report every socket write as failed
  when all of them had actually landed. Always pair item components with the inventory
  components.
- Transfers are reversible and low-risk, so no confirmation workflow is required.
- **All write actions must be logged.** Audit trail is a JSONL file
  (`~/.ghostgpt/audit.log`, `ghostgpt/audit.py`) — no database.
- Surface planned actions to the user when the request involves multiple transfers or a full equipment swap.

### API Isolation Rule
All Bungie API interactions must go through a dedicated service layer (`bungie_service`). No route handler or agent node may call the Bungie API directly. This makes the entire API surface testable and swappable.

---

## Build Engine Design

The build engine is a standalone Python module with no LLM dependency.

```
backend/
  ghostgpt/
    build_engine/
      __init__.py
      optimizer.py       # Main entry point — enumerate and rank builds
      scorer.py          # Scoring function for a complete build
      constraints.py     # Mod and armor constraint enforcement
      armor_search.py    # Filter and rank armor from inventory
      stat_calculator.py # Compute final stats from armor + mods + masterworks
      mod_allocator.py   # Assign mods to armor slots within energy limits
```

The build engine must be fully usable from a Python REPL or test without any LLM running.

### Stat Optimizer — COMPLETE (all planned work landed; recorded 2026-07-02, finished 2026-07-04)

Live testing confirmed the optimizer moves/equips exotic armor with mods + ornament
carry-over. Every known gap from the original plan is now done:

- ~~**Network timeout resilience.**~~ DONE (2026-07-03). Every write path now retries
  transient network errors (BungieAPIError status 0) with backoff, not just throttles:
  transfers, `EquipItems`, postmaster pulls (`_retryable_write`); socket inserts and
  reads already did. A timed-out write that actually landed surfaces as a per-item
  problem, never an aborted run. Re-running `optimize_stats` is the resume path: the
  skip-if-already-socketed guards mean a second run only redoes what's missing.
- ~~**Tier 5 tuning mods.**~~ DONE (2026-07-03). Data-driven per piece: the adapter
  reads `gearTier` from the instance component and each piece's tuning options from its
  tuning socket's reusable plugs (verified live: legendaries trade toward ONE fixed
  stat; exotic class items offer all 30 trades; lower tiers show the socket locked).
  Tuning options are judged by TOTAL capped progress toward all targets first, with the
  scorer's priority order only as tie-break — under strict lexicographic ranking,
  Balanced's +1 to the top target wrongly beat a +5 trade toward a lower target
  (live-verified regression, fixed 2026-07-04). `mod_allocator.allocate_tuning`
  originally picked each piece's trade/Balanced GREEDILY, one piece at a time — its own
  docstring called this only "near-exact." Since Tier 4+ is now the whole candidate
  pool (see below), tuning became the dominant lever, so 2026-08-03 replaced the greedy
  pass with `_allocate_tuning_exact`: an exact brute-force search over every
  tuning-capable piece's options JOINTLY (a build has only 5 armor pieces, each with a
  handful of options, so this is always cheap — bounded by
  `_MAX_TUNING_SEARCH_SPACE`), falling back to the old greedy method only if that
  search space is ever unexpectedly large. `_apply_build_mods` sockets the chosen plugs.
- ~~**Minimum gear tier.**~~ DONE (owner decision 2026-08-03). Only Tier 4+ LEGENDARY
  armor is ever offered to the optimizer as a candidate (`armor_search.MIN_GEAR_TIER`)
  — real players own many interchangeable legendary rolls and are on Tier 5 (or at
  worst Tier 4) gear by now, so legacy pre-Edge-of-Fate legendaries and Tier 1-3
  pieces are excluded from the search space entirely. Deliberately NOT applied to the
  exotic slot (refined same day, still 2026-08-03): exotics are a small,
  often-irreplaceable pool where an older/ungraded roll can still be the best one
  owned, so every owned copy of the locked exotic is still considered regardless of
  tier — this floor only restricts non-exotic slots. The player's currently-equipped
  exotic is, separately, always kept regardless of its own tier even if no other
  copy exists.
- ~~**Artifice armor.**~~ REMOVED (owner decision 2026-08-03, previously DONE
  2026-07-03). The build engine no longer detects or scores artifice armor's free +3
  socket at all — `ArmorPiece` has no `is_artifice`/`artifice_current`/
  `artifice_locked` fields, `armor_adapter.py` has no artifice detection, and
  `mod_allocator.allocate_artifice` is gone. Superseded by the Tier 4+ gear-tier
  restriction above (artifice pieces are always gearTier 0, so they're excluded
  either way) — removed outright rather than left as permanently-dead code.
- ~~**Set bonus perks (user-selectable).**~~ DONE (2026-07-03). The manifest loads
  `DestinyEquipableItemSetDefinition` (56 sets, cached small) and indexes item → set;
  `ArmorPiece.set_hash` carries membership. `optimize_stats` takes `armor_sets` (max
  two, fuzzy-matched against the sets the user owns for that class): one set aims for
  up to 4 pieces (4-piece bonus), two sets aim for 2 each (both 2-piece bonuses), all
  in the non-exotic slots. Set count ranks ABOVE the stat targets (pruning and the
  search-space cap are set-aware); owning fewer pieces degrades gracefully and the
  report says what was achieved ("Techeun's Regalia ×3 (2-piece bonus active — aimed
  for 4...)"). Unmatched set names return the list of sets the user owns. The report
  also lists each set's 2-piece/4-piece perks (name + description, resolved from
  `DestinySandboxPerkDefinition` into the `equipsets2-` cache) with active/inactive
  status, so the agent explains what the bonuses do.
- ~~**Exotic class item safety.**~~ DONE (2026-07-04). Exotic class items
  (Relativism/Solipsism/Stoicism) are pinned to the EXACT equipped instance — their
  random Spirit perk columns make copies non-interchangeable, so the engine never
  trades perks for stats there. Other exotic slots still swap to the best-rolled copy.

### God Roll Analysis — COMPLETE (2026-07-04)

The `god_roll` tool answers "what's the god roll for X?" with the weapon's light.gg
page (where the community-voted PvE/PvP god rolls live). Design decisions:

- **The agent never recites a god roll from memory** — perk metas shift with the
  sandbox; the light.gg link is the source of truth (see agent prompt "GOD ROLLS").
- `ManifestService.weapon_index()` maps display name → manifest hashes for EVERY
  weapon in the game (not just owned), filtered to the three weapon equipment
  buckets so dummy/display copies never match.
- Name resolution reuses the shared fuzzy tiers (exact → substring → difflib,
  cutoff 0.5). Misspellings resolve SILENTLY — the reply just uses the canonical
  name, with no "closest match was..." call-out (user preference).
- **Latest version wins**: reissues share a name across hashes, and hashes are
  random — the newest definition has the highest manifest row `index` (Bungie
  appends; verified live 2026-07-04: old/new Fatebringer = 23463/33334, and
  max-hash picks the WRONG Messenger (Adept)). `ItemDef.index` carries this; the
  stripped cache is `items3-` because of the added field.
- Adept/Timelost/Harrowed variants (same name + " (…)" suffix) are linked
  alongside the base weapon.

---

## Build Request Schema

All build generation starts with a `BuildRequest`. The LLM produces it; the engine consumes it.

```python
class BuildRequest(BaseModel):
    activity_type: str                    # e.g. "grandmaster", "raid", "pvp"
    character_class: str                  # "titan" | "hunter" | "warlock"
    subclass: str | None                  # e.g. "arc", "void", "solar"
    preferred_exotic: str | None          # e.g. "Heart of Inmost Light"
    preferred_weapons: list[str]          # e.g. ["Gjallarhorn", "Revision Zero"]
    stat_priorities: list[str]            # ordered, e.g. ["health", "grenade"]
    constraints: dict[str, Any]           # e.g. {"min_health": 100}
```

---

## MVP Scope

(See "Feature Status" above for the current per-feature state.)

### Phase 1 — Inventory Assistant (🚧 in progress, core working)
- Bungie OAuth login
- Inventory and vault retrieval
- Item search ("Where is my Fatebringer?")
- Filtered item queries ("Show void weapons")

### Phase 2 — Inventory Actions (🚧 in progress, core working)
- Transfer items between characters and vault
- Basic character management

### Phase 3 — Build Generation (✅ stat optimization complete; generation models EXTERNAL)
- Deterministic armor optimization (✅ `optimize_stats` — done)
- **Full build generation and fashion generation are models trained in a
  SEPARATE repo** (owner decision 2026-07-11) and will be brought over here when
  complete. Do NOT build an LLM strategy layer for them in this repo — this
  repo's job is the integration surface: the deterministic engine, the
  `BuildRequest` contract, and the tools that will consume the models' output.

---

## Code Quality Rules

- **Strict typing everywhere.** No `Any` except where genuinely unavoidable and documented.
- **Pydantic v2 models for all data contracts.** Request bodies, response shapes, graph state, build schemas.
- **No hidden magic.** No clever metaclasses, no implicit behavior that isn't obvious from reading the code.
- **Minimize agent autonomy.** The agent orchestrates; deterministic code executes.
- **Favor deterministic behavior.** If the same input can produce different outputs, that is a bug unless it's an LLM explanation layer.
- **Bungie API isolated behind service layers.** Nothing touches the API directly except `BungieService`.
- **All external calls must be mockable.** Every service that talks to Bungie (or any future external system) must accept dependency injection.
- **No databases** (owner decision 2026-07-11). Persistence is files + in-process state; do not introduce PostgreSQL/Redis/etc.

---

## Future Vision (Backlog — Not Yet Scoped)

- Full build generation + fashion generation — TRAINED MODELS from a separate repo, integrated here when complete (see Phase 3 note)
- Immersive web UI: a Three.js 3D Ghost as the centerpiece of a Destiny-styled scene (idle float, shell animation while thinking), with chat/inventory/build panels composed into the scene HUD-style. The 3D Ghost itself already shipped in `web/`; panel composition beyond the current chat/result-card layout is the remaining backlog item. (The README no longer carries a public roadmap — this backlog lives here only.)
- Artifact perk recommendations by activity
- Raid-specific and dungeon-specific build presets
- PvP build recommendations with map/mode awareness
- Usage analytics (most-used weapons, build performance tracking)
- Weapon roll analysis (score the rolls the user OWNS against the god roll — the god-roll light.gg link lookup itself shipped 2026-07-04)
- Vault cleanup recommendations (duplicates, low-roll flagging)
- Build sharing (shareable URLs, community templates)
- Team composition recommendations
- Seasonal mod awareness

---

## Session Continuity Note

This CLAUDE.md is loaded at the start of every session. When continuing work, always read this file first to restore context. Do not re-derive or re-discuss decisions already recorded here unless the user explicitly requests a revision.
