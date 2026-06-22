import { useEffect, useRef, useState } from "react";
import { AgentError, AuthExpiredError, sendMessage } from "./api";
import { clearAuth, connectBungie, getAuth } from "./auth";
import LookupCard from "./LookupCard";
import { parseLookups } from "./lookups";
import type { BungieAuth, ChatMessage } from "./types";

function threadId(): string {
  const existing = sessionStorage.getItem("ghostgpt_thread");
  if (existing) return existing;
  const id = crypto.randomUUID();
  sessionStorage.setItem("ghostgpt_thread", id);
  return id;
}

const SUGGESTIONS = [
  "Where is my Fatebringer?",
  "Show my exotic hand cannons",
  "Move Gjallarhorn to my Titan",
  "How good is my fireteam at raids?",
];

export default function App() {
  const [auth, setAuth] = useState<BungieAuth | null>(() => getAuth());
  const [notice, setNotice] = useState("");
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const thread = useRef(threadId());
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
  }, [messages, busy]);

  function disconnect(reason = "") {
    clearAuth();
    setAuth(null);
    setMessages([]);
    setNotice(reason);
  }

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;

    setMessages((m) => [...m, { id: crypto.randomUUID(), role: "user", text: trimmed }]);
    setInput("");
    setBusy(true);

    try {
      const res = await sendMessage(trimmed, thread.current);
      const lookups = parseLookups(res.reply) ?? undefined;
      setMessages((m) => [
        ...m,
        {
          id: crypto.randomUUID(),
          role: "ghost",
          // Keep the prose as a fallback (and for screen readers): for a lookup it's
          // the payload's `summary`, joined when several lookups came back.
          text: lookups ? lookups.map((l) => l.summary).join("\n\n") : res.reply,
          tools: res.tool_calls,
          lookups,
        },
      ]);
    } catch (err) {
      if (err instanceof AuthExpiredError) {
        disconnect(err.message);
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

  if (!auth) {
    return (
      <div className="gate">
        <Ghostmark />
        <h1>GhostGPT</h1>
        <p>Your Destiny 2 companion. Connect your Bungie account to begin.</p>
        {notice && <div className="notice">{notice}</div>}
        <button className="connect" onClick={connectBungie}>
          Connect with Bungie
        </button>
        <span className="fineprint">Read-only until you ask me to move something.</span>
      </div>
    );
  }

  return (
    <div className="app">
      <header className="bar">
        <div className="ident">
          <Ghostmark small />
          <div>
            <span className="name">GhostGPT</span>
            <span className="status">
              <i className="dot" /> {auth.display_name ?? "Guardian"}
            </span>
          </div>
        </div>
        <button className="ghostbtn" onClick={() => disconnect()}>
          Disconnect
        </button>
      </header>

      <div className="stream" ref={scroller}>
        {messages.length === 0 && (
          <div className="empty">
            <p>What do you need, Guardian?</p>
            <div className="chips">
              {SUGGESTIONS.map((s) => (
                <button key={s} className="chip" onClick={() => send(s)}>
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((m) => (
          <div key={m.id} className={`row ${m.role}`}>
            {m.lookups && m.lookups.length > 0 ? (
              m.lookups.map((lk, i) => <LookupCard key={i} data={lk} />)
            ) : (
              <div className={`bubble${m.error ? " error" : ""}`}>{m.text}</div>
            )}
            {m.error && m.retry && (
              <button className="retry" onClick={() => send(m.retry!)} disabled={busy}>
                ↻ Try again
              </button>
            )}
            {!m.error && m.tools && m.tools.length > 0 && (
              <div className="trace">· {Array.from(new Set(m.tools)).join(" · ")}</div>
            )}
          </div>
        ))}

        {busy && (
          <div className="row ghost">
            <div className="bubble typing">
              <span />
              <span />
              <span />
            </div>
          </div>
        )}
      </div>

      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
      >
        <input
          value={input}
          onChange={(e) => setInput(e.target.value)}
          placeholder="Ask Ghost…"
          autoFocus
          spellCheck
        />
        <button type="submit" disabled={busy || !input.trim()} aria-label="Send">
          <ArrowUp />
        </button>
      </form>
    </div>
  );
}

function Ghostmark({ small }: { small?: boolean }) {
  const size = small ? 26 : 56;
  return (
    <svg className="mark" width={size} height={size} viewBox="0 0 24 24" aria-hidden>
      <path
        d="M12 2 21 7v6c0 3-3.5 5-9 9-5.5-4-9-6-9-9V7l9-5Z"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        strokeLinejoin="round"
      />
      <circle cx="12" cy="11" r="2.4" fill="currentColor" />
    </svg>
  );
}

function ArrowUp() {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden>
      <path
        d="M12 19V5M6 11l6-6 6 6"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
