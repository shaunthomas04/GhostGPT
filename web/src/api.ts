import { getAuth } from "./auth";
import type { ChatResponse } from "./types";

export class AuthExpiredError extends Error {}

// Calls the agent through a same-origin path. Firebase Hosting rewrites /api/chat
// to the Cloud Function, so the actual endpoint URL is never exposed here.
export async function sendMessage(message: string, threadId: string): Promise<ChatResponse> {
  const auth = getAuth();
  if (!auth) throw new AuthExpiredError("Not connected to Bungie.");

  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      message,
      thread_id: threadId,
      access_token: auth.access_token,
      membership_type: auth.membership_type,
      membership_id: auth.membership_id,
    }),
  });

  if (res.status === 401 || res.status === 403) {
    throw new AuthExpiredError("Your Bungie session expired.");
  }
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    throw new Error(detail || `Request failed (${res.status}).`);
  }

  return (await res.json()) as ChatResponse;
}
