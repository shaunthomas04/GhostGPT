# GhostGPT backend (FastAPI)

**This is GhostGPT's production backend — and the only thing you deploy.**
Frontends are separate by design (there can be many); any UI anywhere talks to
this server's small HTTP API. (The Firebase Cloud Functions in `functions/`
were the development-era deployment and are deprecated — same contract, shared
code via `ghostgpt.agent_service`, kept only until removed.)

## Routes

- `POST /api/chat` — one agent turn (`{message, thread_id, access_token,
  membership_type, membership_id}` → `{reply, tool_calls, lookups}`), or
  `{"poll": true, message, thread_id}` for post-timeout result recovery.
  Auth-stateless: every request carries the END USER's Bungie token; nothing is
  stored server-side.
- `GET /api/ask?q=...` — browser convenience for the machine owner: plain-text
  answers using the CLI's saved tokens. Local callers only.
- `GET /api/health` — liveness. `GET /api/docs` — interactive API docs.
- `GET /auth/login` / `GET /auth/callback` — server-side Bungie OAuth (used by
  a same-origin frontend; separate-origin frontends do their own OAuth).
- `/*` — serves a SPA from `web/dist` ONLY if that folder exists (volume-mount
  one into the container if you want an all-in-one box; headless otherwise).

## Run it with Docker

```bash
cp .env.example .env      # fill in YOUR Bungie app + OpenAI keys (below)
docker build -t ghostgpt .
docker run -d --name ghostgpt \
  -p 127.0.0.1:8000:8000 \
  --env-file .env \
  -e ASK_ALLOW_PRIVATE=1 \
  -v ~/.ghostgpt:/data \
  --memory 2g \
  --restart unless-stopped \
  ghostgpt
```

Flag by flag, because each one matters:
- `-p 127.0.0.1:8000:8000` — loopback-only; nothing off the machine can
  connect. For public hosting put a TLS proxy in front (below); never widen
  this bind directly.
- `--env-file .env` — secrets are injected at runtime, never baked into the
  image (`.dockerignore` excludes `.env`).
- `-e ASK_ALLOW_PRIVATE=1` — lets `/api/ask` trust the Docker bridge (NAT hides
  the caller). Safe only together with the loopback bind.
- `-v ~/.ghostgpt:/data` — persists the Destiny manifest cache (~150 MB, else
  re-downloaded every start) and shares the Bungie tokens saved by the CLI.
- `--memory 2g` — the manifest parse peaks near 1 GB.

What you need in `.env`:

1. **A Bungie application** (free): bungie.net → Developer Portal → Create App.
   OAuth Client Type "Confidential" → gives `BUNGIE_API_KEY`,
   `BUNGIE_CLIENT_ID`, `BUNGIE_CLIENT_SECRET`.
2. **An OpenAI key** → `OPENAI_API_KEY`.

**Logging in, locally:** Bungie requires an HTTPS OAuth redirect, so set your
Bungie app's redirect to `https://localhost:7777/callback` and run
`python -m ghostgpt.cli` once on the host — it handles the TLS callback itself
and saves tokens into `~/.ghostgpt`, which the container shares. From then on
`http://localhost:8000/api/ask?q=who was in my last raid` answers straight from
the browser address bar, and tokens auto-refresh.

## Run it bare (development)

```bash
pip install -r backend/requirements.txt
uvicorn backend.main:app --reload        # from the repo root
```

`web/vite.config.ts` proxies `/api` + `/auth` here by default, so
`npm run dev` in `web/` gives hot-reloading UI on the real local agent.

## Hosting it publicly

Put any TLS terminator in front (Caddy does automatic Let's Encrypt certs):

```
api.your-domain.com {
    reverse_proxy 127.0.0.1:8000
}
```

Frontends then point at `https://api.your-domain.com`. Two cautions:

- **You pay the OpenAI bill for every request your server answers**, and there
  is no caller authentication yet beyond a valid Bungie token — treat a public
  instance as personal infrastructure, not an open API, until a server API key
  layer exists.
- Register `https://api.your-domain.com/auth/callback` on your Bungie app only
  if a same-origin frontend uses the server's OAuth routes; separate frontends
  register their own redirect and run their own OAuth.

## Connecting a frontend

- **Same origin** (simplest): build any SPA and volume-mount it —
  `-v ./web/dist:/app/web/dist:ro`. No CORS needed; the server's `/auth/*`
  routes work as-is.
- **Separate origin** (Vercel/Netlify/etc.): set
  `CORS_ORIGIN=https://your-frontend.example` in `.env`. The frontend does its
  own Bungie OAuth and sends the user's token with each `/api/chat` request —
  the API is documented live at `/api/docs`.

## Known limits

- **One worker / one replica.** Conversation memory (and the poll-recovery
  flow) lives in-process (`MemorySaver`). Swap in a durable checkpointer
  before scaling out.
- Tool-layer session state (e.g. the scouted roster) is per-request over HTTP;
  follow-ups re-scout. A per-thread session cache is the planned fix.
- `/api/ask` answers as the token owner's account; it refuses non-local
  callers (see `ASK_ALLOW_PRIVATE` above).
