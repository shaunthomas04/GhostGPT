# GhostGPT — Firebase hosting (optional)

A fully-managed alternative way to host GhostGPT: the web app on **Firebase
Hosting** and the backend as **Cloud Functions (gen2)**. The primary
self-hosting path is the Docker container (see `backend/README.md`) — use this
path if you'd rather not run a server. It deploys in minutes, scales to zero,
and light personal use sits inside the free tier.

Both backends share their agent logic via `ghostgpt/agent_service.py`, so the
two deployments behave identically.

## What gets deployed

| Function | Route (via Hosting) | Purpose |
|---|---|---|
| `chat` | `/api/chat`* | One conversational turn with the agent (also `{"poll": true}` result recovery). |
| `health` | `/api/health` | Liveness probe (no Bungie/LLM calls). |
| `authlogin` | `/auth/login` | Starts Bungie OAuth (CSRF state cookie). |
| `authcallback` | `/auth/callback` | Finishes OAuth, hands tokens to the SPA (localStorage). |
| `authrefresh` | `/auth/refresh` | Trades a refresh token for a fresh auth payload (persistent login). |

\* The deployed frontend does **not** call `/api/chat` through Hosting — it
POSTs to the `chat` function's own `run.app` URL (`VITE_CHAT_URL`, step 6),
because Firebase Hosting cuts rewritten responses at a hard ~60 s while agent
turns can run minutes. `chat` itself runs with 2 GB memory, a 3600 s timeout,
and CORS enabled (auth rides in the request body, never cookies).

## Prerequisites

- Firebase CLI (`npm i -g firebase-tools`), logged in (`firebase login`)
- A Firebase project on the **Blaze** plan (functions + secrets require
  billing; the function scales to zero, so an idle deployment costs ~$0)
- Python 3.12 and Node 20+ locally (predeploy + frontend build)
- Your own [Bungie application](https://www.bungie.net/en/Application) and an
  OpenAI API key

## Setup

1. **Pick your project**

   ```bash
   firebase use --add
   ```

2. **Bungie application** (bungie.net → Application settings):
   - **OAuth Client Type:** `Confidential` — required; refresh tokens (and so
     stay-logged-in) are only issued to confidential clients.
   - **Redirect URL:** `https://<project-id>.web.app/auth/callback`
   - **Scope:** *Read your Destiny 2 information* and *Move or equip Destiny
     gear and other items*.

3. **Secrets** (stored in Secret Manager, injected at runtime):

   ```bash
   firebase functions:secrets:set OPENAI_API_KEY
   firebase functions:secrets:set BUNGIE_API_KEY
   firebase functions:secrets:set BUNGIE_CLIENT_ID
   firebase functions:secrets:set BUNGIE_CLIENT_SECRET
   ```

4. **Non-secret config** — `functions/.env`:

   ```
   GHOSTGPT_HOME=/tmp/ghostgpt
   # Required by Settings() but unused by the web flow (Bungie uses the
   # redirect registered on your app):
   BUNGIE_REDIRECT_URI=https://localhost:7777/callback
   # Optional: LLM_MODEL=gpt-4o
   ```

5. **First deploy** — build the frontend, ship everything:

   ```bash
   cd web && npm ci && npm run build && cd ..
   firebase deploy
   ```

6. **Point chat at the function directly.** Grab the `chat` function's URL from
   the deploy output (or `firebase functions:list --json`), then:

   ```bash
   echo 'VITE_CHAT_URL=https://chat-xxxxxxxxxx-uc.a.run.app' > web/.env.production
   cd web && npm run build && cd ..
   firebase deploy --only hosting
   ```

   Skipping this caps every chat turn at Hosting's ~60 s proxy limit — long
   agent turns (optimizer runs, scouting) will 504.

7. **(Recommended) Manifest seed.** Run the terminal chat (`ghostgpt`) once
   locally so `~/.ghostgpt/manifest/` exists. `sync_package.sh` (the predeploy
   hook) then bundles those parsed cache files (~3.5 MB) into every functions
   deploy, and cold starts read them locally instead of downloading Bungie's
   raw tables. The cache is version-checked against Bungie's live manifest at
   startup, so an outdated seed just re-downloads — never stale data.

## Operational notes

- **Conversation memory is per-instance** (in-process `MemorySaver`): it lasts
  while an instance stays warm and resets when it recycles. Login survives
  regardless — tokens live in the browser and auto-refresh via
  `/auth/refresh`. `max_instances=3` on `chat` caps runaway spend.
- **Costs:** everything scales to zero. The Cloud Run free tier covers roughly
  1,500 two-minute agent turns a month; the bill that matters is OpenAI usage
  per turn.
- The `ghostgpt` package and the manifest seed are **generated at deploy time**
  by `sync_package.sh` (wired through `firebase.json`'s `predeploy` hook) and
  are gitignored — `ghostgpt/` at the repo root is the source of truth.

## Local development

```bash
cd functions
python3.12 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
./sync_package.sh                 # vendor the ghostgpt package + seed
firebase emulators:start --only functions
```

Then:

```bash
curl -X POST http://127.0.0.1:5001/<PROJECT_ID>/us-central1/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"hello Ghost","access_token":"...","membership_type":3,"membership_id":"..."}'
```
