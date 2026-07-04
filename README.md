# GhostGPT

An AI-powered Destiny 2 assistant. Manage your inventory, craft builds, and control your loadouts through natural language — like having a personal Ghost.

> "Build me a Grandmaster Arc Titan."
> "Move Gjallarhorn to my Titan."
> "Where is my Fatebringer?"
> "Save this as a loadout."

## Core principle

The LLM handles intent, strategy, and explanation. A **deterministic build engine** (`ghostgpt/build_engine/`) handles all stat optimization and arithmetic. The two never mix — the engine runs without any LLM and is covered by `tests/`.

The engine models the current **Armor 3.0** sandbox (The Edge of Fate onward): six stats — weapons, health, class, grenade, super, melee — ranging 0–200 with enhanced effects past 100, archetype stat rolls, masterwork (+5 to each unrolled stat), gear tiers, and Tier 5 tuning sockets. All sandbox constants are centralized in `ghostgpt/build_engine/stat_calculator.py` for easy patching after balance updates.

## Architecture

```
User → LangGraph agent (intent_analysis)
         ├─ build pipeline: inventory_retrieval → build_request_generation
         │     → build_optimization (deterministic) → recommendation_generation
         └─ conversational tool loop: characters / inventory / vault / search /
               transfers / equipping / loadouts (all via BungieService)
```

All Bungie API I/O is isolated in `ghostgpt/bungie_service.py`; every write action is audit-logged to `~/.ghostgpt/audit.log`.

## Setup

### 1. Register a Bungie application

1. Go to <https://www.bungie.net/en/Application> and create a new app.
2. **OAuth Client Type:** `Confidential`
3. **Redirect URL:** exactly `https://localhost:7777/callback`
4. **Scope:** check *Read your Destiny 2 information* and *Move or equip Destiny gear and other items*.
5. Note the **API Key**, **OAuth client_id**, and **OAuth client_secret**.

### 2. Configure

```bash
cp .env.example .env
# fill in BUNGIE_API_KEY, BUNGIE_CLIENT_ID, BUNGIE_CLIENT_SECRET, OPENAI_API_KEY
```

### 3. Install and run

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
ghostgpt
```

First run:
- A browser opens for Bungie login. After authorizing, the browser warns about a
  self-signed localhost certificate — choose **Advanced → Proceed**. (If capture
  fails, paste the redirect URL into the terminal when prompted.)
- The Destiny item manifest (~150 MB) is downloaded once per game update and
  cached to `~/.ghostgpt/manifest/`.

### 4. Talk to your Ghost

```
You: where is my gjallarhorn?
You: move it to my titan
You: build me a grandmaster void titan around Heart of Inmost Light, 100 health
You: equip build 1
You: save this as a loadout in slot 3
```

`ghostgpt --reauth` forces a fresh login. Tokens live in `~/.ghostgpt/tokens.json`.

## Tests

```bash
pytest          # build engine tests — no LLM, no network, no API keys needed
```

## Status

Phases 1–4 of the MVP (inventory assistant, inventory actions, loadout management, build generation) are implemented for the CLI, on the current Armor 3.0 stat system. The FastAPI/PostgreSQL/Redis/React service deployment from `CLAUDE.md` is the next milestone — the audit logger and service layer are already interface-driven so they can be swapped in.

### Web UI vision

The React frontend (`web/`) is not meant to be a plain chat box — the goal is a **visual masterpiece** that feels like standing inside a Destiny 2 scene:

- A **3D Ghost rendered with Three.js** as the centerpiece — floating and bobbing idly, shell segments splaying open and spinning while the assistant is thinking, snapping shut when it answers, eye-light tracking activity like a real Ghost scanning the room.
- A cinematic scene around it: Destiny-styled skybox, volumetric light shafts, drifting dust/particles, subtle camera parallax on mouse move.
- The chat, inventory, and build results composed *into* the scene (HUD-style panels) rather than laid out beside it.

### Known limitations / still needs work

The stat optimizer works end to end (including moving/equipping exotics with mod + ornament carry-over), but has known gaps — tracked in detail in `CLAUDE.md` under "Stat Optimizer — Planned Work":

- Tier 5 **tuning mods** and **artifice armor** are both supported — the optimizer picks and sockets each piece's +5/−5 trade (or Balanced Tuning) and each artifice piece's free +3 Forged mod. Write paths retry transient network errors with backoff; re-running an optimization only redoes whatever didn't land.
- **Armor set bonuses**: ask for up to two sets by name ("optimize for max super using the Last Discipline set") — one set aims for its 4-piece bonus, two sets for both 2-piece bonuses, ranked above the stat goals and degrading gracefully when you own fewer pieces. The report explains each tier's bonus perk and whether it's active.
- **Exotic class items are never copy-swapped** — their random Spirit perk rolls make copies non-interchangeable, so the optimizer keeps the exact instance you have equipped (other exotics still upgrade to your best-rolled copy).
- Planned: let the user pick which **set bonus perks** (new tier-system armor sets) a build must include.

The player-scouting activity trackers are functional but **not finished** — a few rely on Bungie data that is incomplete or inconsistent across accounts/eras, so numbers can diverge from third-party trackers.

- **Nightfall / Grandmaster tracking is unverified and likely needs more work.** The Edge of Fate (July 2025) removed Grandmaster Nightfalls and replaced them with the Portal + GM Conquest system, so `nightfall_report` combines legacy GM Nightfall clears with current GM Conquest clears (detected by name from the live manifest). This logic hasn't been validated against a known-good source, and it's unclear whether the GM detection captures every current GM activity or counts them the way players expect. **Revisit and confirm the Grandmaster tracking before relying on it.**
- **Iron Banner** falls back to activity-history aggregation when Bungie's per-mode stats bucket is empty (a known API bug), which can undercount very old play.
- Per-playlist lifetime totals (Competitive, etc.) can differ by a few percent from sites that bank their own PGCR history.
