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
