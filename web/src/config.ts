/** Where the backend lives.
 *
 * Empty (the default) means SAME ORIGIN — correct when the backend serves this
 * app itself, and in dev, where vite proxies /api + /auth to the local server.
 *
 * To point a separately-hosted copy of this frontend at a remote backend, set
 * the base URL at build (or dev) time:
 *
 *     VITE_API_BASE=https://api.example.com npm run build
 *     # or put VITE_API_BASE=... in web/.env.local
 *
 * The server must then allow this frontend's origin: set CORS_ORIGIN (API
 * calls) and FRONTEND_ORIGIN (login handoff) in the server's .env.
 */
export const API_BASE: string = (import.meta.env.VITE_API_BASE ?? "").replace(/\/+$/, "");

/** Where chat turns are POSTed.
 *
 * Default: `${API_BASE}/api/chat` (same-origin, or the Firebase Hosting rewrite).
 * The Hosting rewrite cuts responses at ~60s, so long agent turns get 504'd there.
 * Set VITE_CHAT_URL to the chat function's own URL (e.g. its run.app address) to
 * bypass the Hosting proxy entirely — the function then honors its full timeout.
 * Auth/login and health stay on API_BASE; only chat needs the long-lived path.
 */
export const CHAT_URL: string =
  (import.meta.env.VITE_CHAT_URL ?? "").replace(/\/+$/, "") || `${API_BASE}/api/chat`;

/** True when chat bypasses the Hosting proxy (direct function URL). */
export const CHAT_IS_DIRECT: boolean = Boolean(import.meta.env.VITE_CHAT_URL);
