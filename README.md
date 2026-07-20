<div align="center">

<img src="images/logo.png" alt="GhostGPT" width="420">

**An AI-powered Destiny 2 assistant — like having your own personal Ghost.**

Talk to your inventory in plain English. GhostGPT reads your real characters, vault, and gear
through the Bungie API, and a deterministic engine does the heavy lifting.

[![License: MIT](https://img.shields.io/badge/license-MIT-4fc3d9.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-4fc3d9.svg)](pyproject.toml)
[![Backend: FastAPI](https://img.shields.io/badge/backend-FastAPI-4fc3d9.svg)](backend/README.md)
[![Deploy: Docker or Firebase](https://img.shields.io/badge/deploy-Docker%20%7C%20Firebase-4fc3d9.svg)](functions/README.md)

</div>

<p align="center">
  <img src="images/hero.png" alt="GhostGPT web app mid-conversation, with the 3D Ghost and a result card">
</p>

---

## About

GhostGPT is your own personal Ghost for Destiny 2 — just talk to it, no menus required.
It reads your **real, live account** through the Bungie API and can act on it, and it's
built so the AI never fudges the numbers: a separate deterministic engine handles all the
actual stat math and armor searching, the AI just talks to you and calls the right tool.

**What it can do right now:**

- **Find and move your gear** — search, list, and transfer across characters, vault, and postmaster
- **Optimize your stats** — finds your best armor combo, equips it, and sockets the mods for you (not perfect — it can't brute-force every possible combo and still reply in a reasonable time, but gets close to requested stats)
- **Look up god rolls** — links you straight to the weapon's light.gg website
- **Scout your fireteam** — raid/dungeon clears, GM records, Trials, Crucible, and more for anyone you just played with
- **Check the weekly rotation** — featured raid/dungeon, Nightfall modifiers, what's worth running

**Try asking it:**

- `move everything off my hunter into the vault`
- `optimize my stats for 200 weapons and 100 super`
- `what's the god roll for fatebringer?`
- `how good was vault_goblin at raiding?`
- `what are this week's featured dungeons?`

<p align="center">
  <img src="images/stat-optimizer.png" alt="Stat optimizer result card showing an optimized armor build">
</p>

<table align="center">
  <tr>
    <td align="center" width="50%">
      <img src="images/before.png" alt="Armor stats before optimization" width="100%">
      <br><sub>Before</sub>
    </td>
    <td align="center" width="50%">
      <img src="images/after.png" alt="Armor stats after optimization" width="100%">
      <br><sub>After</sub>
    </td>
  </tr>
</table>

### 🚧 Coming soon

Trained as their own ML models in a separate project, plugging into GhostGPT once they're ready:

- **Automated build crafting** — describe a build ("Grandmaster Arc Titan") and get one back
- **Automated fashion generation** — a matching look assembled from gear you own

### Ways to use it

- **Terminal**: `ghostgpt` — the full chat REPL
- **Browser one-liners**: `http://localhost:8000/api/ask?q=who was in my last raid`
- **Web app**: a Destiny-styled UI with a 3D Ghost and rich result cards (`web/`)

### A note if you're using my hosted version

If you're on a version of GhostGPT that I'm hosting (rather than one you set up yourself),
know that it's running on my own OpenAI API key with a limited budget — if that runs out,
chat will stop working until I top it back up. Running your own server (see **Setup**
below) uses your own key, so it's never affected by that.

---

## Setup

There are three ways to run GhostGPT, in order of effort: try it in a terminal, self-host
the whole stack with Docker, or deploy the managed way with Firebase.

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

### 3. Run it

#### Option A — Terminal (quickest way to try it)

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

#### Option B — Docker (self-hosted server + web UI)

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

Do the terminal login (Option A) once first — the container shares `~/.ghostgpt`, so it
reuses (and auto-refreshes) your session. API docs at `http://localhost:8000/api/docs`.

To serve the web app from the same container instead of hosting it separately, build the
frontend and mount it in — see **[web/README.md](web/README.md)** and
**[backend/README.md](backend/README.md)** for every hosting arrangement (same-origin,
frontend hosted elsewhere, dev mode).

#### Option C — Firebase (managed, optional)

Deploy the whole stack to Firebase instead of running Docker yourself — the web app on
Firebase Hosting and the backend as Cloud Functions. It scales to zero and light personal
use fits the free tier. Full setup guide: **[functions/README.md](functions/README.md)**.

### Tests

```bash
pytest          # fully offline — no LLM, no network, no API keys needed
```

---

## Credits

The web UI's 3D scene uses this Sketchfab model:

- [Low Poly Ghost Shell](https://sketchfab.com/3d-models/low-poly-ghost-shell-51b68488b4f64a5c949579ff8762869c)
  by [denimihailescu](https://sketchfab.com/denimihailescu2006) (CC-BY-NC-4.0) — the Ghost
