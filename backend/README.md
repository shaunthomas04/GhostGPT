# GhostGPT FastAPI backend

The self-hosted counterpart to the Firebase Cloud Functions (`functions/`):
**same routes, same request/response contracts, same error envelope**, so the
web client works against either without changes. Both surfaces share the
agent-access logic through `ghostgpt.agent_service` — neither reimplements it.

## Run

From the **repo root** (the `ghostgpt` package must be importable):

```bash
pip install -r backend/requirements.txt   # fastapi + uvicorn (once)
uvicorn backend.main:app --reload
```

- `POST /api/chat` — one agent turn (`{message, thread_id, access_token,
  membership_type, membership_id}` → `{reply, tool_calls, lookups}`), or
  `{"poll": true, message, thread_id}` for post-timeout result recovery.
- `GET /api/health` — liveness.
- `GET /auth/login` / `GET /auth/callback` — server-side Bungie OAuth.
- `/*` — serves the built SPA (`web/dist`) when present, so one uvicorn
  process is a complete deployment.

Secrets come from the repo-root `.env` via `ghostgpt.config` (BUNGIE_API_KEY,
BUNGIE_CLIENT_ID/SECRET, OPENAI_API_KEY).

## Frontend against the local backend

In `web/vite.config.ts` flip `USE_LOCAL_BACKEND = true`, then `npm run dev` —
the dev server proxies `/api` and `/auth` to `http://127.0.0.1:8000`.

Note on OAuth: Bungie redirects to the redirect URI registered on your Bungie
application. The deployed Hosting URL owns that registration, so the local
`/auth/login` flow only works if you point the Bungie app (or a second app) at
your local callback. For pure frontend work, use the dev-mode button instead.

## Known limits

Conversation memory is an in-process `MemorySaver` keyed by `thread_id` —
fine for one process; swap in a durable checkpointer (Postgres/Redis) before
running multiple workers (`--workers 1` until then).
