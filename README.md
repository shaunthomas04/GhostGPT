<div align="center">

# GhostGPT

**An AI-powered Destiny 2 assistant — like having your own personal Ghost.**

Talk to your inventory in plain English. GhostGPT reads your real characters, vault, and gear
through the Bungie API, and a deterministic engine does the heavy lifting.

</div>

---

## About

GhostGPT is a conversational assistant for Destiny 2. You ask questions or give orders in
plain English (typos and voice-to-text welcome); it answers from your **live account data**
and can act on it — moving gear, equipping optimized armor sets, socketing mods. The LLM only
understands intent and explains results; everything that must be *correct* (stat math, armor
search, API writes) is deterministic, tested code.

### What you can ask

**Find and move your gear:**

```
where is my gjallarhorn?
move it to my titan
move fatebringer and forbearance to my hunter
remove all my warlock's armor
pull everything from the postmaster
inspect my fatebringers            ← every copy with its full perk roll
```

**Optimize your build's stats** (keeps your equipped exotic, equips the winning set,
sockets the mods, carries your shaders/ornaments over):

```
optimize my stats for 100 health and 100 grenade
max super, then melee
optimize for 100 weapons using the Techsec set
```

**Look up god rolls** (links the community-voted rolls on light.gg — never recited
from memory, so never stale):

```
what's the god roll for fatebrigner?
```

**Scout the players you're matched with** (from your most recent activities):

```
who was in my last raid?
how good is my fireteam?           ← ranked comparison, by what you were playing
how good is vault_goblin at raiding?
what's his fastest Vault of Glass?
is the second player good at trials?
how many GMs has solstyce done?
```

**Check the weekly rotation:**

```
what's featured this week?
what are this week's nightfall burns?
what should I run this week?
```

### Ways to use it

- **Terminal**: `ghostgpt` — the full chat REPL.
- **Browser one-liners** (with the server running): type
  `http://localhost:8000/api/ask?q=who was in my last raid` straight into the address bar.
- **Web app**: a Destiny-styled UI with a 3D Ghost, dialog panel, and rich result cards
  (`web/`), talking to the same server.

### Feature status

| Feature | Status | What it does |
|---|---|---|
| **God Roll Analysis** | **Complete** | Any weapon's community god-roll page, typo-tolerant, always the latest reissue |
| **Stat Optimizer** | **Complete** | Re-optimizes the stats of the build you're wearing and equips the result |
| **Inventory Management** | In progress | Search, list, and move items across characters, vault, and postmaster |
| **Activity Reports** | **Complete** | Scout your fireteam: raid/dungeon clears, Trials, Crucible, Gambit, GM records |
| **Weekly Content Report** | **Complete** | Featured raids/dungeons and Nightfall burns (Surges, Threats, Champions, Banes) |
| **Build & Fashion Generation** | External | Trained as separate models (own repo); integrated here when complete |

---

## Setup

### 1. Register a Bungie application

1. Go to <https://www.bungie.net/en/Application> and create a new app (free).
2. **OAuth Client Type:** `Confidential`
3. **Redirect URL:** exactly `https://localhost:7777/callback`
4. **Scope:** check *Read your Destiny 2 information* and *Move or equip Destiny gear and other items*.
5. Note the **API Key**, **OAuth client_id**, and **OAuth client_secret**.

### 2. Configure

```bash
cp .env.example .env
# fill in BUNGIE_API_KEY, BUNGIE_CLIENT_ID, BUNGIE_CLIENT_SECRET, OPENAI_API_KEY
```

### 3A. Run the terminal chat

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

`ghostgpt --reauth` forces a fresh login. Tokens live in `~/.ghostgpt/tokens.json`.

### 3B. Run the server (Docker)

The backend is a single container — the full guide, including the canonical
`docker run` line, public hosting behind TLS, and connecting your own frontend,
lives in **[backend/README.md](backend/README.md)**. Short version:

```bash
docker build -t ghostgpt .
docker run -d --name ghostgpt \
  -p 127.0.0.1:8000:8000 --env-file .env -e ASK_ALLOW_PRIVATE=1 \
  -v ~/.ghostgpt:/data --memory 2g --restart unless-stopped ghostgpt
# then: http://localhost:8000/api/ask?q=what's featured this week
```

Do the terminal login (3A) once first — the container shares `~/.ghostgpt`, so it
reuses (and auto-refreshes) your session. API docs at `http://localhost:8000/api/docs`.

### 3C. Set up the frontend (web app)

The frontend is its own small app in `web/`, with its **own env file** —
`web/.env.local` — separate from the root `.env`. The root `.env` holds the
*backend's* secrets and never touches the frontend; `web/.env.local` holds
exactly one non-secret setting: **which server the frontend talks to**.

```bash
cd web
npm install
cp .env.example .env.local     # only needed if the backend is NOT same-origin
```

**Pick your arrangement** by setting `VITE_API_BASE` in `web/.env.local`:

| Arrangement | `web/.env.local` | Extra |
|---|---|---|
| Developing locally against your local server | leave `VITE_API_BASE` empty (or skip the file) | `npm run dev` proxies `/api` + `/auth` to `http://127.0.0.1:8000` |
| Frontend served **by** the backend | leave it empty | `npm run build`, then mount `web/dist` into the container (see backend/README.md) |
| Frontend hosted **elsewhere** (Vercel, Netlify, your own box), talking to your server | `VITE_API_BASE=https://api.example.com` | the **server's** `.env` must also set `CORS_ORIGIN` and `FRONTEND_ORIGIN` to the frontend's origin |

Then:

```bash
npm run dev      # hot-reloading development at http://localhost:5173
npm run build    # production bundle in web/dist — deploy it anywhere static
```

Notes:
- `VITE_API_BASE` is baked in **at build time** (it's a static bundle) — change the
  target, rebuild.
- No backend at all? The **Local dev — skip auth** button (dev builds only) enters the
  UI with sample data — every result card is previewable by keyword.
- Full details: [web/README.md](web/README.md) (frontend side) and
  [backend/README.md](backend/README.md) (server side).

### 3D. Or: host everything on Firebase (managed, optional)

Instead of running the Docker server (3B) and hosting the frontend yourself
(3C/4), you can deploy the whole stack to Firebase — the web app on Firebase
Hosting and the backend as Cloud Functions. It scales to zero and light
personal use fits the free tier. Full setup guide:
**[functions/README.md](functions/README.md)**.

### 4. Making the frontend and backend talk to each other

Three complete, working pairings. In every one of them, the flow is the same:
the frontend sends API calls to the server named by `VITE_API_BASE` (empty =
its own origin), and the login button walks the browser through the **server's**
`/auth/*` routes.

**A. Everything local (development)**

| Side | Do this |
|---|---|
| Backend | `uvicorn backend.main:app --reload` (repo root) — or the Docker run line from 3B |
| Frontend | `cd web && npm run dev` — leave `web/.env.local` unset |
| Talk? | The dev server proxies `/api` + `/auth` to `127.0.0.1:8000` automatically |

Logging in locally (Bungie's HTTPS-redirect rule blocks the browser flow on
plain-http localhost): run the terminal chat once (3A), then click
**Local dev — real data (CLI session)** on the connect gate — the frontend
adopts the server's saved session (dev builds only; the endpoint behind it is
localhost-guarded). For UI-only work, **Local dev — sample data** needs no
login or backend at all.

**B. One server serves both (self-host, simplest production)**

| Side | Do this |
|---|---|
| Frontend | `cd web && npm run build` — leave `web/.env.local` unset |
| Backend | run the container with the SPA mounted in: add `-v ./web/dist:/app/web/dist:ro` to the 3B run line (bare `uvicorn` from the repo root picks `web/dist` up automatically) |
| Talk? | Same origin — no CORS, no extra env. Open `http://localhost:8000` |

For a *public* box, put a TLS proxy in front (Caddy: `reverse_proxy 127.0.0.1:8000`)
and register `https://your-domain/auth/callback` as your Bungie app's redirect —
then the login button works end to end for anyone.

**C. Frontend hosted elsewhere, pointed at your server**

| Side | Do this |
|---|---|
| Frontend | `web/.env.local`: `VITE_API_BASE=https://api.example.com` → `npm run build` → deploy `web/dist` to any static host (say it lands at `https://my-ghost.app`) |
| Backend (root `.env`) | `CORS_ORIGIN=https://my-ghost.app` and `FRONTEND_ORIGIN=https://my-ghost.app` — restart the server |
| Bungie app | register `https://api.example.com/auth/callback` as the redirect URL |
| Talk? | API calls are allowed by `CORS_ORIGIN`; the login button hops to the server, and `FRONTEND_ORIGIN` makes the callback hand the session back to `https://my-ghost.app` (via URL fragment) |

The rule of thumb: **`VITE_API_BASE` tells the frontend where the server is;
`CORS_ORIGIN` + `FRONTEND_ORIGIN` tell the server where the frontend is.** Set
neither for same-origin, set all three (to the two respective URLs) for split
hosting. One more: a Bungie app has a single redirect URL — the CLI flow uses
`https://localhost:7777/callback`, a public web login uses your server's
`/auth/callback`, so pick per app (or make two Bungie apps, they're free).

### Tests

```bash
pytest          # fully offline — no LLM, no network, no API keys needed
```

---

## Feature notes

### God Roll Analysis

- **Typo and voice-to-text tolerant.** "galahorn" resolves to Gjallarhorn; names are
  fuzzy-matched against every weapon in the live manifest, owned or not.
- **Always the latest version.** Reissued weapons link the newest definition, so the
  perk pool is current. Adept / Timelost / Harrowed variants are linked alongside.
- Ghost never recites a roll from memory — the light.gg link is the source of truth.

### Stat Optimizer

- Keeps your **equipped exotic** (upgrading to your best-rolled copy — except exotic
  class items, whose random Spirit perks are never traded away).
- Searches every armor piece you own, **moves the winning set onto your guardian, and
  equips it** as one batched set.
- Sockets the **stat mods**, Tier 5 **tuning mods**, and **artifice +3 mods** needed to
  hit your targets, and **carries your old build over**: functional mods, shaders, and
  ornaments (exotic ornament included).
- Supports **armor set bonuses**: one set aims at its 4-piece bonus, two sets at both
  2-piece bonuses, with each bonus perk explained.
- Write paths retry transient network errors; re-running only redoes what didn't land.
- Models the current **Armor 3.0** sandbox (six stats 0–200, archetypes, masterworks,
  gear tiers, tuning, legacy artifice). Sandbox constants live in
  `ghostgpt/build_engine/stat_calculator.py` for easy patching after balance updates.

### Activity Reports (player scouting)

Raid and dungeon clear reports (with verified fastest *full* clears), Trials, Crucible,
Competitive, Iron Banner, Gambit, and Grandmaster records (GM Nightfalls of every era +
GM/Ultimate Conquests in one lifetime total, legacy/current split shown), plus
whole-roster comparisons ranked by whatever the roster was playing. Every lookup renders
as a card in the web UI with Ghost's one-line take.

Known limitations (inherent to Bungie's API): fastest-full-clear verification checks each
player's 25 shortest completions, so heavy checkpoint-farmers can show "no full clear";
Iron Banner falls back to history aggregation when Bungie's per-mode bucket is empty
(known API bug); per-playlist totals can differ slightly from PGCR-banking tracker sites.

### Weekly Content Report

Featured raids/dungeons detected from the live weekly challenge rotation (the same signal
community trackers show) and Nightfall tiers with resolved modifiers — Surges, Threats,
Overcharged weapons, Champions, Banes. Weekly *pinnacle* rewards were retired in The Edge
of Fate; the report explains what replaced them instead of inventing a list.

## How It Works

**The LLM is not the optimizer.** It handles intent and explanation; a deterministic
build engine (`ghostgpt/build_engine/`) does all enumeration, stat math, and ranking —
reproducible, testable, and usable from a REPL with no LLM running.

```
User → agent (intent, tool orchestration)
         ├─ deterministic tools: inventory / transfers / god rolls / scouting /
         │     weekly content / stat optimization   (all via BungieService)
         └─ structured lookup payloads → UI cards + Ghost's narrated take
```

All Bungie API I/O is isolated in `ghostgpt/bungie_service.py`; every write action is
audit-logged to `~/.ghostgpt/audit.log`. No databases — persistence is files plus
in-process session state, by design.

## Roadmap

- **Build & fashion generation** — trained models (separate repo), integrated here when
  complete: "build me a Grandmaster Arc Titan" from a single prompt
- **Immersive web UI** — inventory/build panels composed into the 3D Ghost scene HUD-style
- Weapon roll scoring (grade *your* rolls against the god roll), vault cleanup
  recommendations, artifact perk recommendations, build sharing

## Credits

The web UI's 3D scene uses this Sketchfab model:

- [Low Poly Ghost Shell](https://sketchfab.com/3d-models/low-poly-ghost-shell-51b68488b4f64a5c949579ff8762869c)
  by [denimihailescu](https://sketchfab.com/denimihailescu2006) (CC-BY-NC-4.0) — the Ghost
