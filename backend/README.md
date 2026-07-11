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

- **You pay the OpenAI bill for every request your server answers** — so on any
  publicly reachable instance, set `SERVER_API_KEY` in `.env`: `/api/chat` then
  requires a matching `X-GhostGPT-Key` header from callers (your frontend sends
  it). Leave it empty for loopback-only personal servers.
- Register `https://api.your-domain.com/auth/callback` on your Bungie app only
  if a same-origin frontend uses the server's OAuth routes; separate frontends
  register their own redirect and run their own OAuth.

## Connecting a frontend

The bundled web app (and any frontend built like it) targets a server via ONE
knob: `VITE_API_BASE`. Three arrangements:

- **Same origin** (simplest): serve the frontend from this server — volume-mount
  a built SPA at `-v ./web/dist:/app/web/dist:ro`. Leave `VITE_API_BASE`,
  `CORS_ORIGIN`, and `FRONTEND_ORIGIN` all empty. Login and API just work.
- **Separate origin, bundled frontend** (Vercel/Netlify/your own box): build the
  web app pointed at the server, and tell the server about the frontend:

  ```bash
  # frontend side (web/):
  VITE_API_BASE=https://api.example.com npm run build   # or web/.env.local

  # server side (.env):
  CORS_ORIGIN=https://my-ghost.app       # lets the frontend call /api/chat
  FRONTEND_ORIGIN=https://my-ghost.app   # login handoff: /auth/callback
                                         # redirects back to the frontend with
                                         # the auth payload in the URL fragment
  ```

  With both set, the "Connect with Bungie" button works cross-origin: the
  browser hops to the server's `/auth/login`, Bungie authenticates, and the
  callback bounces back to the frontend carrying the session.
- **Your own custom frontend**: same `CORS_ORIGIN` setup; either reuse the
  server's `/auth/*` flow exactly as above, or run your own Bungie OAuth and
  send the user's token with each `/api/chat` request. The API is documented
  live at `/api/docs`.

## Known limits

- **One worker / one replica.** Conversation memory, the poll-recovery flow,
  and the per-thread session cache live in-process — an accepted constraint
  (no databases, by design).
- Sessions (conversation + scouted rosters + report caches) don't survive a
  server restart; they also idle out after 30 minutes.
- `/api/ask` answers as the token owner's account; it refuses non-local
  callers (see `ASK_ALLOW_PRIVATE` above).
