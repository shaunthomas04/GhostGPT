# GhostGPT — Web

A React + TypeScript chat client for the GhostGPT agent: 3D Ghost scene, dialog
panel, and a result card per lookup kind.

## Pointing it at a server

The app talks to whatever backend `VITE_API_BASE` names — that's the only knob:

| You want | `VITE_API_BASE` | Notes |
|---|---|---|
| Local dev against a local server | *(unset)* | `npm run dev` proxies `/api` + `/auth` to `http://127.0.0.1:8000` (run `uvicorn backend.main:app --reload` from the repo root) |
| A build served BY the backend | *(unset)* | same origin — mount `web/dist` into the container (`backend/README.md`) |
| A build hosted elsewhere (Vercel/Netlify/…) pointed at your server | `https://api.example.com` | set at build time (below); the SERVER must also set `CORS_ORIGIN` and `FRONTEND_ORIGIN` to this frontend's origin |

```bash
# one-off:
VITE_API_BASE=https://api.example.com npm run build

# or persist it:
cp .env.example .env.local     # edit VITE_API_BASE, then npm run build / npm run dev
```

How cross-origin login works: **Connect with Bungie** navigates the browser to
`{VITE_API_BASE}/auth/login`; the server does the OAuth exchange (the client
secret never reaches the browser) and — because `FRONTEND_ORIGIN` is set —
redirects back here with the auth payload in the **URL fragment** (never sent
to any server or logged). `auth.ts` adopts it into `sessionStorage` and scrubs
the address bar. On a same-origin deployment the callback writes
`sessionStorage` directly instead.

Tokens live only in `sessionStorage` (cleared on tab close / Disconnect); the
access token lasts ~1 hour, then the app drops back to the connect screen.

## Develop

```bash
cd web
npm install
npm run dev          # http://localhost:5173, proxying to the local backend
```

Two dev-only buttons on the connect gate (compiled out of production builds;
both governed by `DEV_LOGIN_ENABLED` in `src/auth.ts`):

- **Local dev — sample data**: no backend, no login — chat against canned data;
  type `weekly`, `raid`, `nightfall`, `multi`, `error`, … to preview every card
  (`src/devMock.ts`).
- **Local dev — real data (CLI session)**: adopts the Bungie session the CLI
  saved (`python -m ghostgpt.cli`, run once) from the local server's
  localhost-guarded `/api/devsession` — real account data without a browser
  OAuth round-trip, which Bungie's HTTPS-redirect rule blocks on plain-http
  localhost.

## Build

```bash
npm run build        # outputs web/dist
```

Deploy `web/dist` anywhere static — or hand it to the backend to serve
(volume-mount, see `backend/README.md`).

---

*Legacy note: the Firebase Hosting + Cloud Functions deployment this app
originally targeted is deprecated (`functions/`); the FastAPI backend is the
production path. To point dev at the old deployed site anyway, flip
`USE_LOCAL_BACKEND` in `vite.config.ts`.*
