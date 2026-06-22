# GhostGPT — Web

A small React + TypeScript chat client for the GhostGPT agent.

## How it stays private

The app only ever calls **same-origin** paths:

- `/api/chat` → the `chat` function
- `/auth/login`, `/auth/callback` → the OAuth functions

Firebase Hosting **rewrites** (in the root `firebase.json`) map those to the
Cloud Functions server-side, so the real Cloud Run URLs never appear in the
client bundle or the browser network tab. (A browser app can't hide *that* it
calls `/api/chat` — but the actual function endpoint is masked.)

## Bungie auth flow

1. User clicks **Connect with Bungie** → navigates to `/auth/login`.
2. `authlogin` redirects to Bungie with a CSRF `state` cookie.
3. Bungie redirects back to `/auth/callback`; `authcallback` exchanges the code
   for tokens **server-side** (the client secret never reaches the browser),
   resolves the Destiny membership, and returns a tiny page that stashes the
   access token in `sessionStorage` and bounces to `/`.
4. `chat` requests send that access token in the body.

Tokens live only in `sessionStorage` (cleared on tab close / Disconnect). The
access token lasts ~1 hour; on expiry the app drops back to the connect screen.

## One-time setup (required before it works)

In your **Bungie app settings** (https://www.bungie.net/en/Application), set the
OAuth **Redirect URL** to your hosting callback:

```
https://ghostgpt-agent.web.app/auth/callback
```

Set the client id/secret as Firebase secrets (used by the auth functions):

```bash
firebase functions:secrets:set BUNGIE_CLIENT_ID
firebase functions:secrets:set BUNGIE_CLIENT_SECRET
```

## Develop

```bash
cd web
npm install
npm run dev          # http://localhost:5173
```

Dev proxies `/api` and `/auth` to the deployed Hosting site (see
`HOSTING_ORIGIN` in `vite.config.ts`), so the functions must be deployed first.

## Build & deploy

```bash
npm run build                       # outputs web/dist
firebase deploy --only functions,hosting
```

After deploying the new functions, allow public invocation for the two OAuth
functions (same as chat/health):

```bash
for fn in authlogin authcallback; do
  gcloud run services add-iam-policy-binding $fn \
    --member=allUsers --role=roles/run.invoker \
    --region us-central1 --project ghostgpt-agent
done
```
