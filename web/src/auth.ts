import { API_BASE } from "./config";
import type { BungieAuth } from "./types";

const AUTH_KEY = "ghostgpt_auth";

function saveAuth(auth: BungieAuth): void {
  localStorage.setItem(AUTH_KEY, JSON.stringify(auth));
}

// Cross-origin login handoff: when the BACKEND is on another origin (see
// config.ts), its /auth/callback can't write our localStorage — instead it
// redirects here with the auth payload in the URL FRAGMENT (never sent to any
// server, never logged). Adopt it, then scrub it from the address bar/history.
function adoptAuthFromHash(): void {
  const match = window.location.hash.match(/^#ghostgpt_auth=(.+)$/);
  if (!match) return;
  try {
    const payload = JSON.parse(decodeURIComponent(match[1])) as BungieAuth;
    if (payload.access_token) {
      saveAuth(payload);
    }
  } catch {
    // malformed fragment — ignore it, but still scrub it below
  }
  history.replaceState(null, "", window.location.pathname + window.location.search);
}

// The auth payload is written to localStorage by the /auth/callback page
// (same-origin backend) or arrives in the URL fragment (cross-origin backend).
// localStorage so the session survives closed tabs; Disconnect (or a failed
// refresh) clears it. Pre-persistence sessions in sessionStorage are migrated.
export function getAuth(): BungieAuth | null {
  adoptAuthFromHash();
  const legacy = sessionStorage.getItem(AUTH_KEY);
  if (legacy && !localStorage.getItem(AUTH_KEY)) {
    localStorage.setItem(AUTH_KEY, legacy);
  }
  if (legacy) sessionStorage.removeItem(AUTH_KEY);
  const raw = localStorage.getItem(AUTH_KEY);
  if (!raw) return null;
  try {
    const parsed = JSON.parse(raw) as BungieAuth;
    return parsed.access_token ? parsed : null;
  } catch {
    return null;
  }
}

export function clearAuth(): void {
  localStorage.removeItem(AUTH_KEY);
  sessionStorage.removeItem(AUTH_KEY);
}

/** Seconds of headroom: refresh when the access token is this close to dying. */
const REFRESH_MARGIN_S = 120;

// One refresh in flight at a time — concurrent callers share its result.
let refreshing: Promise<BungieAuth | null> | null = null;

/** The stored auth, refreshed via the backend when it's about to expire.
 * Returns null when there's no session or the refresh was rejected (the
 * stored auth is cleared — the caller should show the connect gate). */
export async function ensureFreshAuth(): Promise<BungieAuth | null> {
  const auth = getAuth();
  if (!auth) return null;
  // Dev payloads and pre-persistence payloads have no expiry — use as-is.
  if (isDevAuth(auth) || !auth.expires_at) return auth;
  if (auth.expires_at - Date.now() / 1000 > REFRESH_MARGIN_S) return auth;
  if (!auth.refresh_token) {
    // Public-client Bungie app: no refresh possible, the session is over.
    clearAuth();
    return null;
  }
  refreshing ??= (async () => {
    try {
      const res = await fetch(`${API_BASE}/auth/refresh`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ refresh_token: auth.refresh_token }),
      });
      if (!res.ok) {
        if (res.status === 400 || res.status === 401) {
          // Expired/revoked refresh token → back to the connect gate.
          clearAuth();
          return null;
        }
        // Transient server trouble (5xx): hand back the stale auth — the API
        // call will surface auth_expired if it truly is dead.
        return auth;
      }
      const fresh = (await res.json()) as BungieAuth;
      if (!fresh.access_token) return auth;
      saveAuth(fresh);
      return fresh;
    } catch {
      return auth; // network hiccup — keep the session, retry next call
    } finally {
      refreshing = null;
    }
  })();
  return refreshing;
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
  saveAuth(auth);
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
    saveAuth(auth);
    return auth;
  } catch {
    return null;
  }
}
