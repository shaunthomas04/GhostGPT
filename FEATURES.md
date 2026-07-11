# GhostGPT — Feature Roadmap

Working checklist of what we want to build. This is a living document — reorder,
re-scope, add, and check things off as we go. `CLAUDE.md` remains the authority on
*how* things are built (architecture, the LLM-is-not-the-optimizer rule, the
service-isolation rule). This file tracks *what* we build and *in what order*.

Status legend: `[ ]` not started · `[~]` in progress · `[x]` done

---

## Phase 0 — Project Foundation
- [x] Package skeleton (`ghostgpt/` package, `pyproject.toml`, dependencies)
- [x] Config layer (`pydantic-settings`, `.env.example`, secrets handling)
- [~] Logging setup (audit trail in place; no general app logging yet)
- [x] Test harness (pytest) + CI-ready layout
- [x] CLI entry point for local testing without a frontend

## Phase 1 — Inventory Assistant (read-only)
- [x] Bungie OAuth 2.0 login flow
- [x] `BungieService` layer (all API calls isolated, mockable, DI-friendly)
- [~] Manifest fetch + cache (item names/types cached; stats/perk tables not yet)
- [x] Character retrieval (class, power, id) — stats/subclass later
- [x] Inventory + vault retrieval (equipped + unequipped)
- [x] Item search — "Where is my Fatebringer?"
- [~] Filtered queries (name/type filters done; "duplicates"/element later)
- [x] LLM agent skeleton (assistant ⇄ tools loop)
- [x] God-roll lookup — `god_roll` tool: typo-tolerant fuzzy match against EVERY
      weapon in the game (manifest `weapon_index()`, weapon buckets only) → the
      weapon's light.gg page (community god rolls). Links the LATEST version when
      a weapon has reissues (manifest row `index`; hashes are random) plus any
      Adept/Timelost/Harrowed variants. Misspellings resolve silently — no
      "closest match" call-out. The agent never recites rolls from memory.

## Phase 2 — Inventory Actions (write)
- [x] Transfer items (character ↔ vault, character ↔ character) — `remove_item`
      (all copies → vault), `move_item` (→ character/vault: takes a LIST of names
      so several items move in one call, and `all_copies=True` moves every copy
      of each name), `remove_all_items` (bulk), `inspect_item` (full per-roll
      perks + ids for precise targeting by instance_id); fuzzy name/perk/class
      matching; vault-/character-full handled
- [x] Equip a SET (`BungieService.equip_items` → Bungie `EquipItems`, batched,
      throttle-aware, audit-logged) — used by the stat optimizer to equip its result
- [x] Audit logging of all write actions (JSONL — the permanent design; no DB)
- [x] Surface planned multi-transfer actions to the user before executing
      (reports what moved after acting)
- [x] Current-guardian awareness — actions default to the character you're
      currently playing (newest `dateLastPlayed`); "me"/"current" aliases and an
      "all characters" escape hatch
- [x] Postmaster — `list_postmaster` and `pull_from_postmaster` (by name/all,
      instanced + stackable items), current-guardian default
- [ ] Basic character management

> **Loadouts are OUT OF SCOPE** (product decision, 2026-07-04): GhostGPT must never
> create, save, or apply Bungie loadouts. Equipping happens only as the direct
> result of a build/stat optimization.

## Phase 3 — Build Generation
- [~] Deterministic build engine (no LLM dependency) — **re-stat slice done**: keep a
      build's exotic/subclass/mods, search all owned armor for the best stat
      distribution (DIM-style). Pure, REPL-/test-able (`tests/test_build_engine.py`):
  - [x] `stat_calculator` — Armor 3.0 stat math (six stats, mods, tuning, base strip)
  - [x] `armor` — `ArmorPiece` model (slot, exotic, base, gear tier, energy)
  - [x] `armor_search` — filter to class/slot, pin the exotic, Pareto-prune each slot
  - [x] `mod_allocator` — place one stat mod per piece: cover minimums, then priority
  - [x] `constraints` — one-per-slot / ≤1-exotic + minimum-stat gates
  - [x] `scorer` — rank by stated priorities, then total
  - [x] `optimizer` — `StatOptimizationRequest` (an ordered list of (stat, target)
        goals) → enumerate + rank `BuildResult`s by how close each set gets, in order
- [x] Live `ArmorPiece` adapter (`armor_adapter.py`) — profile fetches item stats
      (304) + instance energy (300); manifest carries plug `investmentStats`/energy;
      `base` derived by structurally stripping the socketed stat mod, tuning, and
      artifice plugs. Validated against real gear 2026-07-03 (plug-shape detection,
      `gearTier` from the instance component, artifice socket detection).
- [x] LLM tool + NL parsing → `StatOptimizationRequest` — `optimize_stats` tool wired
      into the agent + prompt. Stat optimizer (not a build maker): locks the exotic the
      user is CURRENTLY wearing automatically, re-stats the rest of their armor for the
      requested stats ("optimize for 100 health and 100 grenade", "max super"), EQUIPS
      the best set on the guardian (transfer + batched equip), sockets the chosen stat
      mods via InsertSocketPlugFree (`BungieService.insert_socket_plug_free` +
      `build_engine/mods.py`), AND carries the old build's functional mods onto the
      swapped-in pieces (`_carry_over_mods` / `functional_mods_in_sockets`) — verified
      against live gear; the AdvancedWriteActions gate turned out NOT to apply. Socket
      writes are slow, so inserts use a long timeout and verify-by-re-read. Per-piece
      reserved energy (carried mods) feeds through `ArmorPiece.reserved_energy`
      (`_reserve_carried_mod_energy`) so over-energy inserts are avoided.
- [x] Tier-5 tuning in the allocator — DONE 2026-07-03 (`allocate_tuning`, called by
      the optimizer; data-driven per piece from the tuning socket's reusable plugs;
      total-capped-progress ranking with priority order as tie-break, live-verified
      regression fixed 2026-07-04). See CLAUDE.md "Stat Optimizer — COMPLETE".
- [ ] Full build generation + fashion generation — EXTERNAL: models trained in a
      separate repo, brought over here when complete (owner decision 2026-07-11).
      This repo's part is the integration surface only: the deterministic engine,
      the `BuildRequest` contract, and tools consuming the models' output. Do not
      build an in-repo LLM strategy layer.

## Player Scouting (read-only)
- [x] Scout roster from most recent activity — `scout_players` (optionally by
      kind: raid / dungeon / trials / pvp / gambit / nightfall). Reads the PGCR,
      caches the roster in session state for follow-ups.
- [x] Fireteam fallback — live fireteam membership isn't exposed by Bungie, so
      "who's in my fireteam?" explains that and scouts the most recent activity.
- [x] Player analysis — `analyze_player` (raid/dungeon clears, total activities,
      PvP K/D, Beginner→Expert rating; optional specific-activity clear count via
      AggregateActivityStats) and `rank_players` (rank the roster by experience).
- [x] Trials of Osiris report — `trials_report` (competitive shape: matches, win
      rate, K/D, flawless runs, skill rating Below average→Excellent). Aggregated
      from mode-84 match history (Bungie has no Trials lifetime stat block); flawless
      count from the Metrics component (1100), omitted when a player's metrics are
      private.
- [x] Crucible (base PvP) report — `crucible_report` (matches, win rate, K/D, KDA,
      skill rating Below average→Excellent). Read straight from the account's
      `allPvP.allTime` block, so it's a true lifetime aggregate with no
      match-history pagination or cap (unlike Trials). For TRIALS specifically the
      LLM uses `trials_report`; plain "Crucible"/"PvP" routes here. Competitive is
      INCLUDED in this all-PvP total.
- [x] Competitive (ranked) report — `competitive_report`, scoped to the ranked
      playlist (DestinyActivityModeType 69). LIFETIME matches, win/loss, win rate,
      K/D, KAD, kills, deaths, assists. Read via GetHistoricalStats with
      characterId=0 — Bungie's all-characters merge, which INCLUDES deleted
      characters (summing current characters undercounts badly: ~180 vs ~386 for a
      veteran). Ratios come straight from Bungie's merged killsDeathsRatio /
      killsDeathsAssists. No skill rating. The LLM routes "competitive"/"comp"/
      "ranked" here; general PvP stays on `crucible_report`.
- [x] Iron Banner report — `iron_banner_report` (mode 19). LIFETIME matches,
      win/loss, win rate, K/D, KAD, kills, deaths, assists. Primary source is the
      characterId=0 all-characters merge (shares `_parse_pvp_mode` with Competitive);
      no IB-specific stats exist, so it's the Competitive shape scoped to IB. FALLBACK:
      Bungie's per-mode aggregate bucket is EMPTY for some accounts (a known API bug —
      Bungie-net/api #252, #1380; the same accounts have allPvP data but a blank
      ironBanner bucket), so when the bucket returns 0 matches we aggregate the mode-19
      activity history instead (`aggregate_pvp_history`). That recovers most of the
      record but is bounded by how far Bungie's history reaches (can undercount very
      old play vs PGCR-banking trackers). The LLM routes "Iron Banner"/"IB" here.
- [x] Nightfall / Grandmaster report — `nightfall_report`. Lifetime GRANDMASTER clears
      across all THREE eras (verified live 2026-07-07): The Ordeal GMs ("The Ordeal:
      Grandmaster: Broodhold"), named GM Nightfalls, and the GM Conquests that replaced
      them in The Edge of Fate — Conquest clears confirmed landing on the ": Customize"
      hashes. All carry "Grandmaster" in the manifest name, so the name-based filter
      `grandmaster_groups()` stays current as content rotates; one strike's eras merge
      into one family even where Conquest names dropped a leading "The " or a
      "Battleground" infix ("Arms Dealer" → "The Arms Dealer", "Heist Mars" → "Heist
      Battleground: Mars"). Ultimate Conquests — the Portal tier ABOVE Grandmaster —
      fold into the GM total (product decision 2026-07-07); Expert/Master Conquests
      stay excluded (they map to the old Legend/Master tiers nobody counted).
      Totalled from AggregateActivityStats via the raid/dungeon clear engine
      (`build_clear_report`), plus best legacy per-strike Nightfall scores from the
      Metrics component (`NIGHTFALL_SCORE_METRICS` — a FROZEN set, since EoF retired
      Nightfall scoring for the Portal's A/B rank; labeled historical, omitted when a
      player has none). The unreliable mode-16 aggregate (reports ~11 cleared vs 55 GM
      clears) is deliberately NOT used. No skill rating.
- [x] Gambit report — `gambit_report` (PvEvP). LIFETIME matches, win/loss, invasion
      kills (Guardians), motes deposited/denied, Primeval damage, PvE mob kills. Read
      via GetHistoricalStats characterId=0 (all-characters merge; the merged
      `allPvECompetitive` bucket reports 0). Deliberately NO single K/D — mob (PvE)
      and invasion (Guardian) kills are kept separate since Gambit `kills` is mostly
      PvE adds. `invasions`/`blockers_sent` are era-dependent (0 on older accounts),
      so those lines are omitted when 0. No skill rating.
- [x] Raid & dungeon reports — `raid_report` / `dungeon_report` (raid.report-style).
      Per activity: CLEARS = final-encounter completions (checkpoint runs included,
      from AggregateActivityStats) and FASTEST = a verified start-to-finish full
      clear (resolved by checking each instance's PGCR `activityWasStartedFromBeginning`,
      shortest-first, bounded). Activities with only checkpoint completions are
      flagged "no full clear". Raid and dungeon clears feed the experience rating
      instead of Bungie's unreliable merged mode stats. The two tools share one
      generic clear-report engine (`build_clear_report` + family groups from the
      manifest).
- [x] Specific-activity report — `activity_report` (player + activity name). Uses
      the manifest raid/dungeon family tables to auto-detect whether the named
      activity is a raid or dungeon, then reports just that activity's clears +
      verified fastest full clear. Deterministic fuzzy name matching (difflib;
      "salvations edge" → "Salvation's Edge") plus a shorthand alias table
      ("vog" → "Vault of Glass").
- [x] Roster-first resolution — report tools resolve a player by checking the recent
      fireteam first (auto-scouting the most recent activity if no roster is cached,
      and fuzzy-matching the name), then fall back to direct Bungie-name lookup. The
      CLI also preloads the last fireteam into session memory on startup.
- [x] Direct player lookup — when a player isn't in the roster but a full Bungie
      name (Guardian#1234) is given, look them up via SearchDestinyPlayerByBungieName
      and analyze/raid-report them directly; otherwise report "can't find them".

## Activities / World State (read-only)
- [x] Weekly content report — `weekly_report` (2026-07-08). This week's raids and
      dungeons with FEATURED detection: a family is featured when one of its
      availableActivities entries (profile component 204) carries the weekly
      `challenges` objective — live-verified against community trackers. Master
      availability is NOT the signal (Root of Nightmares had Master up unfeatured
      the week this shipped). Current-expansion content (Desert Perpetual,
      Equilibrium) always shows featured — its challenge is always active. Plus
      the Nightfall tiers with live modifiers: Surges, Threats, Overcharged
      weapons, Champions, Shields, Banes. Modifier text `{var:N}` placeholders are
      resolved from ProfileStringVariables (component 1200) so "25% bonus" reads
      as a real number. Deterministic parsing lives in `weekly.py`; modifier
      names/descriptions come from a new stripped `modifierdefs-` manifest cache.
      Raid challenge-mode rotation entries and unnamed modifiers are filtered;
      "Customize"/"Matchmade" tier mirrors are skipped. NOTE: new raids/dungeons
      that ship without manifest mode tags must be added to `_KNOWN_RAIDS` /
      `_KNOWN_DUNGEONS` (The Desert Perpetual shipped untagged).
- [x] Pinnacle question answered honestly (2026-07-07): The Edge of Fate RETIRED
      weekly pinnacle rewards — character milestones carry no pinnacle reward
      categories (verified live). weekly_report says gear tiers come from Portal
      difficulty instead of inventing a checklist.
- [ ] Reset countdown (milestone startDate/endDate are available on the public
      milestones endpoint if wanted)
- [ ] Nightfall strike NAME resolution — the rotator activities are literally
      named "Nightfall: Expert" etc.; the week's strike name needs another source

## Orchestration (cross-cutting, per CLAUDE.md)
- [ ] LangGraph graph with named nodes (intent_analysis, inventory_retrieval,
      character_retrieval, build_request_generation, build_optimization,
      recommendation_generation, equipment_transfer)
- [ ] Strongly-typed Pydantic graph state

## Infrastructure
- [x] FastAPI backend — `backend/main.py` (2026-07-10): **the production
      backend** (the Firebase functions were a dev-era choice, now DEPRECATED —
      see CLAUDE.md "Deployment"). Same routes/contracts/error envelope as the
      functions had; agent access shared via `ghostgpt/agent_service.py` (shape a
      turn, run a turn, poll a checkpointed turn, OAuth code exchange). Serves
      `web/dist` when built (one process = full deployment); `/api/docs` gives
      self-hosters interactive API docs; `CORS_ORIGIN` env enables a separately-
      hosted frontend; `/api/ask?q=...` answers the machine owner in plain text
      (local callers only; `ASK_ALLOW_PRIVATE` for Docker NAT). vite dev proxies
      to it via `USE_LOCAL_BACKEND` in web/vite.config.ts. In-process MemorySaver
      → single worker until a durable checkpointer lands.
- [x] Docker (2026-07-11) — BACKEND-ONLY image (`Dockerfile`, 347 MB): frontends
      are deliberately not baked in (multiple UIs planned; serve one same-origin
      by volume-mounting a built SPA at /app/web/dist, or cross-origin via
      CORS_ORIGIN). No compose file — a single service is a saved `docker run`;
      the canonical run line (loopback-bound port, --env-file at runtime — .env
      NEVER baked in, ~/.ghostgpt mounted at /data for manifest cache + CLI
      tokens, 2g memory) lives in backend/README.md. Smoke-tested live
      2026-07-11 with that exact line: health/docs 200, root 404 (headless ✓),
      real agent turns via /api/ask, `.env` confirmed absent from the image.
- [~] React + TypeScript frontend — `web/` (Vite + React + three.js): Ghost scene,
      chat dialog, and a lookup card per payload kind (scouting reports, weekly
      report). Still to come: inventory/build panels (see README "Web UI vision").
> **No databases** (owner decision 2026-07-11): persistence is files + in-process
> state, permanently. The single-worker constraint that comes with in-process
> conversation memory is accepted.

- [x] Per-thread session cache (2026-07-11) — `agent_service.restore_session`/
      `save_session`: the scouted roster + per-player report caches survive
      across HTTP turns (keyed by thread_id, 30-min TTL, LRU cap 200), so
      follow-ups like "rank them" stay on the SAME roster instead of
      re-scouting. In-process by design.
- [x] Server API key (2026-07-11) — set `SERVER_API_KEY` and POST /api/chat
      (poll included) requires a matching `X-GhostGPT-Key` header; for publicly
      reachable instances, since every turn spends the operator's OpenAI money.
      Empty = no caller auth (loopback-only personal servers).

---

## Backlog — Future Vision (not yet scoped)
- [ ] Weekly meta awareness (parse TWAB + community sources)
- [ ] Artifact perk recommendations by activity
- [ ] Raid / dungeon-specific build presets
- [ ] PvP builds with map/mode awareness
- [ ] Usage analytics (most-used weapons, build performance)
- [ ] Weapon roll scoring — grade the rolls the user OWNS against the god roll
      (the god-roll light.gg link lookup itself shipped 2026-07-04)
- [ ] Vault cleanup recommendations (duplicates, low-roll flagging)
- [ ] Build sharing (shareable URLs, community templates)
- [ ] Team composition recommendations
- [ ] Seasonal mod awareness

---

## Now / Next / Notes
> Use this section to tell me what to build right now. I'll work top-down from
> whatever you put here.

**Building now:**
-

**Up next:**
-

**Notes / changes:**
-
