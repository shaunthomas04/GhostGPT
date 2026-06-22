import { getAuth } from "./auth";
import type { ChatResponse } from "./types";

// Thrown when the Bungie session is gone — the UI bounces back to the connect
// screen. Everything else is an AgentError the user can retry.
export class AuthExpiredError extends Error {}
export class AgentError extends Error {}

// Just over Firebase Hosting's ~60s proxy limit, so we surface a friendly
// timeout instead of the browser hanging or a raw 503.
const REQUEST_TIMEOUT_MS = 70_000;

interface ErrorBody {
  error?: string;
  code?: string;
}

// Calls the agent through a same-origin path. Firebase Hosting rewrites /api/chat
// to the Cloud Function, so the real endpoint URL is never exposed here.
export async function sendMessage(message: string, threadId: string): Promise<ChatResponse> {
  const auth = getAuth();
  if (!auth) throw new AuthExpiredError("Not connected to Bungie.");

  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);

  let res: Response;
  try {
    res = await fetch("/api/chat", {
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
      throw new AgentError("That one took too long to come back. Try again, or break it into smaller steps.");
    }
    throw new AgentError("Couldn't reach the server. Check your connection and try again.");
  } finally {
    window.clearTimeout(timer);
  }

  if (res.ok) {
    return (await res.json()) as ChatResponse;
  }

  // The error body is normally JSON ({error, code}) but can be plain text/HTML
  // (e.g. a Hosting 503), so read once and parse defensively.
  const raw = await res.text().catch(() => "");
  let body: ErrorBody = {};
  try {
    body = JSON.parse(raw) as ErrorBody;
  } catch {
    body = { error: raw };
  }

  if (res.status === 401 || res.status === 403 || body.code === "auth_expired") {
    throw new AuthExpiredError(body.error || "Your Bungie session expired.");
  }
  if (res.status === 503 || res.status === 504) {
    throw new AgentError("Ghost is taking too long on that one. Try again, or split it into smaller steps.");
  }
  throw new AgentError(body.error || `Request failed (${res.status}).`);
}
