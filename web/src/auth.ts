import type { BungieAuth } from "./types";

const AUTH_KEY = "ghostgpt_auth";

// The auth payload is written to sessionStorage by the /auth/callback page after
// the server-side token exchange. We only read it here.
export function getAuth(): BungieAuth | null {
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

// Kick off Bungie OAuth. Navigates to the same-origin /auth/login route, which
// Hosting rewrites to the server function — the client never sees Bungie's
// client id/secret or the Cloud Run URL.
export function connectBungie(): void {
  window.location.assign("/auth/login");
}

// ── Local dev bypass ──────────────────────────────────────────────────────────
// Lets the chat UI be worked on with no Bungie auth and no backend. The connect
// gate offers it only under `vite dev` (import.meta.env.DEV) — production builds
// compile the flag to false, so the button and the mock replies are dead code
// there. While active, api.ts answers from canned sample data (devMock.ts).

/** Master switch for the local-dev bypass. Flip to false to hide the
 * "Local dev — skip auth" button and the mock replies even under `npm run dev`
 * (production builds never include them either way). */
const DEV_LOGIN_ENABLED = false;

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
