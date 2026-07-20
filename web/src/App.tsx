import { Suspense, lazy, useEffect, useRef, useState } from "react";
import { AgentError, AuthExpiredError, TimeoutError, pollResult, sendMessage } from "./api";
import {
  DEV_LOGIN_AVAILABLE,
  clearAuth,
  connectBungie,
  enterDevMode,
  enterLocalSession,
  ensureFreshAuth,
  getAuth,
  isDevAuth,
} from "./auth";
import DialogPanel from "./DialogPanel";
import type { BungieAuth, ChatMessage, ChatResponse } from "./types";

// three.js dominates the bundle — load the scene as its own chunk so the HUD
// paints immediately and the tableau fades in when ready.
const GhostScene = lazy(() => import("./scene/GhostScene"));

function threadId(): string {
  const existing = sessionStorage.getItem("ghostgpt_thread");
  if (existing) return existing;
  const id = crypto.randomUUID();
  sessionStorage.setItem("ghostgpt_thread", id);
  return id;
}

// One starter per completed feature: item search, transfers, god-roll lookup,
// stat optimization, the weekly report, and player scouting.
const SUGGESTIONS = [
  "Where is my Fatebringer?",
  "Move Gjallarhorn to my Titan",
  "What's the god roll for Fatebringer?",
  "Optimize my stats for 100 health and 100 grenade",
  "What's featured this week?",
  "How good was my last fireteam?",
];

// Local-dev gallery starters — each previews a different card kind (devMock.ts).
const SUGGESTIONS_DEV = ["weekly", "raid", "nightfall", "multi"];

export default function App() {
  const [auth, setAuth] = useState<BungieAuth | null>(() => getAuth());
  const [notice, setNotice] = useState("");

  // Returning visitor: silently refresh a stored session that's near expiry, or
  // drop to the connect gate if the refresh token itself is dead.
  useEffect(() => {
    void ensureFreshAuth().then(setAuth);
  }, []);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const thread = useRef(threadId());

  function disconnect(reason = "") {
    clearAuth();
    setAuth(null);
    setMessages([]);
    setNotice(reason);
  }

  function ghostMessage(res: ChatResponse): ChatMessage {
    const lookups = res.lookups && res.lookups.length > 0 ? res.lookups : undefined;
    return {
      id: crypto.randomUUID(),
      role: "ghost",
      // For a lookup turn the card(s) carry the data and `reply` is Ghost's
      // natural-language take shown beneath them; for a plain turn it's the answer.
      text: res.reply,
      tools: res.tool_calls,
      lookups,
    };
  }

  /** The request outlived the ~60s Hosting proxy, but the backend keeps working
   * (up to 5 min) and checkpoints the finished turn — poll it out instead of
   * showing an error. Replaces the placeholder message in place. */
  async function recoverTimedOutTurn(trimmed: string, placeholderId: string) {
    const POLL_EVERY_MS = 6_000;
    const MAX_POLLS = 45; // ~4.5 min — past the function's own 5-minute ceiling

    for (let i = 0; i < MAX_POLLS; i++) {
      await new Promise((r) => setTimeout(r, POLL_EVERY_MS));
      const outcome = await pollResult(trimmed, thread.current);
      if (outcome.status === "done") {
        setMessages((m) => m.map((msg) => (msg.id === placeholderId ? ghostMessage(outcome) : msg)));
        return;
      }
      // "pending" → keep waiting. "unknown" → this poll may have hit a different
      // server instance; keep trying, a later poll can land on the right one.
    }
    setMessages((m) =>
      m.map((msg) =>
        msg.id === placeholderId
          ? {
              id: placeholderId,
              role: "ghost" as const,
              text: "That one really took too long, and I couldn't recover the result. Try again, or break it into smaller steps.",
              error: true,
              retry: trimmed,
            }
          : msg,
      ),
    );
  }

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;

    setMessages((m) => [...m, { id: crypto.randomUUID(), role: "user", text: trimmed }]);
    setInput("");
    setBusy(true);

    try {
      const res = await sendMessage(trimmed, thread.current);
      setMessages((m) => [...m, ghostMessage(res)]);
    } catch (err) {
      if (err instanceof AuthExpiredError) {
        disconnect(err.message);
        return;
      }
      if (err instanceof TimeoutError) {
        const placeholderId = crypto.randomUUID();
        setMessages((m) => [
          ...m,
          {
            id: placeholderId,
            role: "ghost",
            text: "Still working on that one — heavy requests can take a couple of minutes. Hold tight, Guardian…",
          },
        ]);
        await recoverTimedOutTurn(trimmed, placeholderId);
        return;
      }
      const text2 =
        err instanceof AgentError || err instanceof Error
          ? err.message
          : "Something went wrong, Guardian.";
      setMessages((m) => [
        ...m,
        { id: crypto.randomUUID(), role: "ghost", text: text2, error: true, retry: trimmed },
      ]);
    } finally {
      setBusy(false);
    }
  }

  // ── Connect gate: the ghost.jpeg tableau, Ghost held out over the hand ──────
  if (!auth) {
    return (
      <div className="stage">
        <Suspense fallback={null}>
          <GhostScene mode="idle" centered />
        </Suspense>
        <div className="gate">
          <div className="nameplate center">
            <div className="plate-bar" />
            <h1>GhostGPT</h1>
            <p>Your Destiny 2 companion. Connect Bungie account to begin.</p>
          </div>
          {notice && <div className="notice">{notice}</div>}
          <button className="option connect" onClick={connectBungie}>
            <ConnectGlyph />
            Connect with Bungie
          </button>
          {DEV_LOGIN_AVAILABLE && (
            <>
              <button className="option dev" onClick={() => setAuth(enterDevMode())}>
                Local dev — sample data
              </button>
              <button
                className="option dev"
                onClick={async () => {
                  const session = await enterLocalSession();
                  if (session) setAuth(session);
                  else setNotice("No local session — run `python -m ghostgpt.cli` once, with the server up.");
                }}
              >
                Local dev — real data (CLI session)
              </button>
            </>
          )}
        </div>
      </div>
    );
  }

  // ── Chat: dialog.png layout — scene left, dialog panel right, nameplate low ─
  return (
    <div className="stage">
      <Suspense fallback={null}>
        <GhostScene mode={busy ? "thinking" : "idle"} />
      </Suspense>

      <div className="hud-top">
        <span className="hud-status">
          <i className="dot" /> {auth.display_name ?? "Guardian"}
        </span>
        <button className="hud-btn" onClick={() => disconnect()}>
          Disconnect
        </button>
      </div>

      <div className="nameplate">
        <div className="plate-bar" />
        <h1>Ghost</h1>
        <p>Your personal Ghost. Manages your inventory and optimizes your gear.</p>
      </div>

      <DialogPanel
        messages={messages}
        busy={busy}
        input={input}
        suggestions={isDevAuth(auth) ? SUGGESTIONS_DEV : SUGGESTIONS}
        onInput={setInput}
        onSend={send}
      />
    </div>
  );
}

function ConnectGlyph() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" aria-hidden>
      <path
        d="M12 2 21 7v6c0 3-3.5 5-9 9-5.5-4-9-6-9-9V7l9-5Z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinejoin="round"
      />
      <circle cx="12" cy="11" r="2.4" fill="currentColor" />
    </svg>
  );
}
