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
