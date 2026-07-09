<div align="center">

# GhostGPT

**An AI-powered Destiny 2 assistant — like having your own personal Ghost.**

Talk to your inventory in plain English. GhostGPT reads your real characters, vault, and gear
through the Bungie API, and a deterministic engine does the heavy lifting.


</div>

---

```
You: optimize my stats for 100 health and 100 grenade
You: what's the god roll for fatebrigner?          
You: where is my gjallarhorn? move it to my titan
You: how good is the second player at Salvation's Edge?
```


## Feature Status

| Feature | Status | What it does |
|---|---|---|
| **God Roll Analysis** |  **Complete** | Ask for any weapon's god roll and get its [light.gg](https://www.light.gg) community god-roll page |
| **Stat Optimizer** | **Complete** | Re-optimizes the stats of the build you're wearing and equips the result on your guardian |
|  **Inventory Management** |  In progress | Search, list, and move items across characters, vault, and postmaster |
|  **Activity Reports** | **Complete** | Scout your fireteam: raid/dungeon clears, Trials, Crucible, Gambit, and GM reports |
|  **Weekly Content Report** | **Complete** | This week's featured raids/dungeons and Nightfall burns (Surges, Threats, Champions, Banes) |

##  God Roll Analysis 

Ask for the god roll of **any weapon in the game** — owned or not:

- **Typo and voice-to-text tolerant.** "galahorn" resolves to Gjallarhorn; the name is
  fuzzy-matched against every weapon in the live manifest.
- **Always the latest version.** When a weapon has been reissued, the link points at the
  newest version (detected from the manifest definition order), so the perk pool is current.
- **Variants included.** Adept / Timelost / Harrowed flavors are linked alongside the base weapon.
- The link goes to the weapon's light.gg page, where the community-voted PvE and PvP god
  rolls live — Ghost never recites a roll from memory, so the answer can't go stale.

## Stat Optimizer 

Say the stats you want ("100 health, then max grenade") and GhostGPT re-optimizes the build
you're currently wearing, end to end:

- Keeps your **equipped exotic** (and upgrades it to your best-rolled copy — except exotic
  class items, whose random Spirit perks are never traded away).
- Searches every armor piece you own, **moves the winning set onto your guardian, and equips it**
  as one batched set.
- Sockets the **stat mods**, Tier 5 **tuning mods**, and **artifice +3 mods** needed to hit
  your targets.
- **Carries your old build over**: functional mods, shaders, and ornaments (exotic ornament
  included) land on the swapped-in pieces, so the guardian ends up build-ready and looking the same.
- Supports **armor set bonuses**: ask for up to two sets by name — one set aims at its 4-piece
  bonus, two sets at both 2-piece bonuses — and the report explains each bonus perk and
  whether it's active.
- Write paths retry transient network errors with backoff; re-running an optimization only
  redoes whatever didn't land.

Models the current **Armor 3.0** sandbox (The Edge of Fate onward): six stats 0–200,
archetype rolls, masterworks, gear tiers, tuning sockets, and legacy artifice armor. All
sandbox constants live in `ghostgpt/build_engine/stat_calculator.py` for easy patching after
balance updates.

## Inventory Management — in progress

Working today: item search ("where is my Fatebringer?"), filtered character/vault/postmaster
listings, transfers between characters and the vault (one item, several items in one prompt,
every copy of an item, by-perk narrowing, or bulk armor/weapon clears on one or all
characters), and postmaster pulls — all typo-tolerant, all defaulting to the guardian you're
playing.
Still to come: full natural-language build generation.

##  Activity Reports (Player Scouting)

Scout the players in your recent activities and ask how good they are: raid and dungeon clear
reports (with verified fastest full clears), Trials, Crucible, Competitive, Iron Banner,
Gambit, and Grandmaster reports (legacy GM Nightfalls, GM Conquests, and Ultimate Conquests
combined into one lifetime record, with the legacy/current-era split shown), plus
whole-roster rankings. The UI renders each lookup as a structured card with Ghost's one-line
take.

Known limitations (inherent to Bungie's API):

- **Fastest full clears** are verified by checking a player's 25 shortest completions per
  activity against their PGCRs, so a heavy checkpoint-farmer can show "no full clear" even
  though one exists deeper in their history. Clear totals are unaffected.
- **Iron Banner** falls back to activity-history aggregation when Bungie's per-mode bucket is
  empty (a known API bug), which can undercount very old play.
- Per-playlist lifetime totals can differ by a few percent from sites that bank their own
  PGCR history.

##  Weekly Content Report

Ask "what's going on this week?" and get the weekly reset state straight from your profile:
which raids and dungeons are **featured** (their weekly challenge is active — the same
signal community trackers show), and the Nightfall tiers with their live modifiers —
Surges, Threats, Overcharged weapons, Champions, and Banes, with real percentages resolved.
Weekly *pinnacle* rewards were retired in The Edge of Fate (gear tier now comes from Portal
difficulty), and the report says so instead of inventing a list.

## How It Works

**The LLM is not the optimizer.** It handles intent, strategy, and explanation; a
deterministic build engine (`ghostgpt/build_engine/`) does all enumeration, stat math, and
ranking — reproducible, testable, and usable from a REPL with no LLM running.

```
User → LangGraph agent (intent, tool orchestration)
         ├─ build pipeline: inventory_retrieval → build_request_generation
         │     → build_optimization (deterministic) → recommendation_generation
         └─ conversational tool loop: characters / inventory / vault / god rolls /
               transfers / scouting reports (all via BungieService)
```

All Bungie API I/O is isolated in `ghostgpt/bungie_service.py`; every write action is
audit-logged to `~/.ghostgpt/audit.log`.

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
You: what's the god roll for shayura's wrath?
You: optimize my stats for 100 health and 100 grenade using the Techsec set
You: how good is my fireteam at raids?
```

`ghostgpt --reauth` forces a fresh login. Tokens live in `~/.ghostgpt/tokens.json`.

## Tests

```bash
pytest          # fully offline — no LLM, no network, no API keys needed
```

## Roadmap

- **Full build generation** — "build me a Grandmaster Arc Titan" from a single prompt
- **Immersive web UI** — a Three.js 3D Ghost as the centerpiece of a Destiny-styled scene:
  idle float, shell splaying open while thinking, chat/inventory/build panels composed into
  the scene HUD-style
- **Service deployment** — FastAPI + PostgreSQL + Redis + React (the audit logger and service
  layer are already interface-driven so they can be swapped in)
- Weapon roll scoring (grade *your* rolls against the god roll), vault cleanup
  recommendations, artifact perk recommendations, build sharing

## Credits

The web UI's 3D scene uses this Sketchfab model:

- [Low Poly Ghost Shell](https://sketchfab.com/3d-models/low-poly-ghost-shell-51b68488b4f64a5c949579ff8762869c)
  by [denimihailescu](https://sketchfab.com/denimihailescu2006) (CC-BY-NC-4.0) — the Ghost
