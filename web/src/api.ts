import { ensureFreshAuth, isDevAuth } from "./auth";
import { CHAT_IS_DIRECT, CHAT_URL } from "./config";
import type { ChatResponse } from "./types";

// Thrown when the Bungie session is gone — the UI bounces back to the connect
// screen. Everything else is an AgentError the user can retry.
export class AuthExpiredError extends Error {}
export class AgentError extends Error {}
// The request outlived a proxy limit, but the backend is (likely) still working —
// the caller should poll for the finished result instead of showing an error.
export class TimeoutError extends AgentError {}

// Through the Hosting rewrite: just over its ~60s proxy limit, so we surface a
// friendly timeout instead of the browser hanging or a raw 503. Direct to the
// function there is no proxy cap — allow 10 minutes, with poll recovery as the
// safety net for anything longer.
const REQUEST_TIMEOUT_MS = CHAT_IS_DIRECT ? 600_000 : 70_000;

interface ErrorBody {
  error?: string;
  code?: string;
}

// Calls the agent at CHAT_URL — either the same-origin /api/chat path (Hosting
// rewrite / FastAPI) or, when VITE_CHAT_URL is set, the Cloud Function directly.
export async function sendMessage(message: string, threadId: string): Promise<ChatResponse> {
  // Refreshes the Bungie token first when it's about to expire, so long-lived
  // sessions never send a dead token.
  const auth = await ensureFreshAuth();
  if (!auth) throw new AuthExpiredError("Your Bungie session expired — reconnect to keep going.");

  // Local dev (vite dev only): answer from canned samples — no backend, no auth.
  if (isDevAuth(auth)) {
    const { devReply } = await import("./devMock");
    return devReply(message);
  }

  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  let res: Response;
  try {
    res = await fetch(CHAT_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        message,
        thread_id: threadId,
        access_token: auth.access_token,
        membership_type: auth.membership_type,
        membership_id: auth.membership_id,
      }),
      signal: controller.signal,
    });
  } catch (err) {
    if (err instanceof DOMException && err.name === "AbortError") {
      throw new TimeoutError("That one took too long to come back.");
    }
    throw new AgentError("Couldn't reach the server. Check your connection and try again.");
  } finally {
    window.clearTimeout(timer);
  }

  if (res.ok) {
    return (await res.json()) as ChatResponse;
  }

  // The error body is normally JSON ({error, code}) but can be plain text/HTML
  // (e.g. a Hosting 503), so read once and parse defensively — never surface a
  // raw HTML blob as the error message.
  const raw = await res.text().catch(() => "");
  let body: ErrorBody = {};
  try {
    body = JSON.parse(raw) as ErrorBody;
  } catch {
    body = { error: raw.trimStart().startsWith("<") ? "" : raw };
  }

  if (res.status === 401 || res.status === 403 || body.code === "auth_expired") {
    throw new AuthExpiredError(body.error || "Your Bungie session expired.");
  }
  if (body.code === "rate_limited") {
    throw new AgentError(body.error || "Bungie is rate-limiting us. Give it a few seconds and try again.");
  }
  if (res.status === 503 || res.status === 504) {
    // A proxy gave up before the function finished; the function keeps
    // working — the result is recoverable by polling.
    throw new TimeoutError("The proxy gave up before Ghost finished.");
  }
  throw new AgentError(body.error || `Request failed (${res.status}).`);
}

export type PollOutcome =
  | { status: "pending" | "unknown" }
  | ({ status: "done" } & ChatResponse);

/** Ask the backend for the checkpointed result of a turn that outlived the
 * proxy — no tokens needed; nothing is re-run. */
export async function pollResult(message: string, threadId: string): Promise<PollOutcome> {
  try {
    // Must hit the SAME endpoint as sendMessage — the checkpoint lives in that
    // function's in-process memory.
    const res = await fetch(CHAT_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ poll: true, message, thread_id: threadId }),
    });
    if (!res.ok) return { status: "unknown" };
    return (await res.json()) as PollOutcome;
  } catch {
    return { status: "unknown" };
  }
}
