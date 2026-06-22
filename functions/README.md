# GhostGPT — Firebase Functions

HTTP endpoints that expose the GhostGPT LangGraph agent (`ghostgpt.agent`) so a
web/mobile client can talk to Ghost without the terminal REPL.

## Endpoints

| Function | Method | Purpose |
|---|---|---|
| `chat`   | POST   | One conversational turn with the agent. |
| `health` | GET    | Liveness probe (no Bungie/LLM calls). |

### `chat` request

```jsonc
{
  "message": "where is my Fatebringer?",
  "thread_id": "user-1234",          // optional; enables conversation memory
  "access_token": "<bungie oauth access token>",
  "membership_type": 3,
  "membership_id": "4611686018..."
}
```

### `chat` response

```json
{ "reply": "It's on your Hunter, Guardian.", "tool_calls": ["find_item"] }
```

## Auth model

Bungie OAuth is interactive (browser + redirect), so it can't run inside a
stateless function the way the CLI does. The **client** performs OAuth and sends
its Bungie tokens with each `chat` request. The function builds a short-lived
`BungieService` per call and never persists tokens.

> To do OAuth server-side, add a function pair (`/auth/start` redirecting to
> Bungie, `/auth/callback` exchanging the code) mirroring `ghostgpt/auth.py`,
> and store the resulting tokens in Firestore keyed by the signed-in user.

## Architecture notes

- **Manifest** is loaded once per warm instance and cached at module scope
  (`_get_manifest`). It writes to `settings.ghostgpt_home / "manifest"`; on Cloud
  Functions only `/tmp` is writable, so set `GHOSTGPT_HOME=/tmp/ghostgpt`.
- **Conversation memory** uses an in-process `MemorySaver`, keyed by `thread_id`.
  It survives only while an instance stays warm and is **not** shared across
  instances. For durable, multi-instance memory swap in a Firestore/Redis
  LangGraph checkpointer.
- The `ghostgpt` package is **vendored** into `functions/ghostgpt/` at deploy
  time by `sync_package.sh` (wired through the `predeploy` hook in
  `firebase.json`), because Cloud Build only uploads the functions directory.
  The vendored copy is gitignored.

## Configuration / secrets

The agent reads config from environment variables via `ghostgpt.config.Settings`.
Store the sensitive ones as Firebase secrets:

```bash
firebase functions:secrets:set OPENAI_API_KEY
firebase functions:secrets:set BUNGIE_API_KEY
```

Non-secret settings (set in `functions/.env` or via deploy env):

```
GHOSTGPT_HOME=/tmp/ghostgpt
LLM_MODEL=gpt-4o
```

> Note: `Settings` currently also requires `BUNGIE_CLIENT_ID` /
> `BUNGIE_CLIENT_SECRET` / `BUNGIE_REDIRECT_URI`. The `chat` path doesn't use
> them (the client owns OAuth), but they must be present for `Settings()` to
> instantiate. Provide dummy values if you don't add the server-side OAuth flow.

## Local development

```bash
cd functions
python3.12 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
./sync_package.sh                 # vendor the ghostgpt package
firebase emulators:start --only functions
```

Then:

```bash
curl -X POST http://127.0.0.1:5001/<PROJECT_ID>/us-central1/chat \
  -H 'Content-Type: application/json' \
  -d '{"message":"hello Ghost","access_token":"...","membership_type":3,"membership_id":"..."}'
```

## Deploy

```bash
firebase deploy --only functions
```

(First run `firebase use --add` to pick the Firebase project.)
