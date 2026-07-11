import { API_BASE } from "./config";
import type { BungieAuth } from "./types";

const AUTH_KEY = "ghostgpt_auth";

// Cross-origin login handoff: when the BACKEND is on another origin (see
// config.ts), its /auth/callback can't write our sessionStorage — instead it
// redirects here with the auth payload in the URL FRAGMENT (never sent to any
// server, never logged). Adopt it, then scrub it from the address bar/history.
function adoptAuthFromHash(): void {
  const match = window.location.hash.match(/^#ghostgpt_auth=(.+)$/);
  if (!match) return;
  try {
    const payload = JSON.parse(decodeURIComponent(match[1])) as BungieAuth;
    if (payload.access_token) {
      sessionStorage.setItem(AUTH_KEY, JSON.stringify(payload));
    }
  } catch {
    // malformed fragment — ignore it, but still scrub it below
  }
  history.replaceState(null, "", window.location.pathname + window.location.search);
}

// The auth payload is written to sessionStorage by the /auth/callback page
// (same-origin backend) or arrives in the URL fragment (cross-origin backend).
export function getAuth(): BungieAuth | null {
  adoptAuthFromHash();
  const raw = sessionStorage.getItem(AUTH_KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as BungieAuth;
    return parsed.access_token ? parsed : null;
  } catch {
    return null;
  }
}

export function clearAuth(): void {
  sessionStorage.removeItem(AUTH_KEY);
}

// Kick off Bungie OAuth on the backend (same-origin by default; API_BASE when
// the backend lives elsewhere). The token exchange happens server-side — the
// client never sees Bungie's client id/secret.
export function connectBungie(): void {
  window.location.assign(`${API_BASE}/auth/login`);
}

// ── Local dev bypass ──────────────────────────────────────────────────────────
// Lets the chat UI be worked on with no Bungie auth and no backend. The connect
// gate offers it only under `vite dev` (import.meta.env.DEV) — production builds
// compile the flag to false, so the button and the mock replies are dead code
// there. While active, api.ts answers from canned sample data (devMock.ts).

/** Master switch for the local-dev bypass. Flip to false to hide the
 * "Local dev — skip auth" button and the mock replies even under `npm run dev`
 * (production builds never include them either way). */
const DEV_LOGIN_ENABLED = true;

/** True only when the dev bypass is togglable-on AND we're running `vite dev`. */
export const DEV_LOGIN_AVAILABLE = DEV_LOGIN_ENABLED && import.meta.env.DEV;

const DEV_TOKEN = "local-dev";

export function isDevAuth(auth: BungieAuth | null): boolean {
  return DEV_LOGIN_AVAILABLE && auth?.access_token === DEV_TOKEN;
}

export function enterDevMode(): BungieAuth {
  const auth: BungieAuth = {
    access_token: DEV_TOKEN,
    membership_type: 0,
    membership_id: "0",
    display_name: "Dev Guardian",
  };
  sessionStorage.setItem(AUTH_KEY, JSON.stringify(auth));
  return auth;
}

/** Dev builds only: adopt the CLI's saved Bungie session from the LOCAL server
 * (`/api/devsession`, localhost-guarded) — real account data during frontend
 * development without a browser OAuth round-trip. Null when there's no local
 * server or no saved session (run `python -m ghostgpt.cli` once). */
export async function enterLocalSession(): Promise<BungieAuth | null> {
  try {
    const res = await fetch(`${API_BASE}/api/devsession`);
    if (!res.ok) return null;
    const auth = (await res.json()) as BungieAuth;
    if (!auth.access_token) return null;
    sessionStorage.setItem(AUTH_KEY, JSON.stringify(auth));
    return auth;
  } catch {
    return null;
  }
}
