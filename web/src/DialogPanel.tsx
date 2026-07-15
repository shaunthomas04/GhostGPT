import { useEffect, useRef } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import LookupCard from "./LookupCard";
import type { ChatMessage } from "./types";

/** The right-hand NPC dialog panel, styled after Destiny 2's speak-to-vendor
 * screen: uppercase underlined header, italic dialog paragraphs for Ghost,
 * option-styled lines for the player, and an "Accept"-like composer row. */

interface Props {
  messages: ChatMessage[];
  busy: boolean;
  input: string;
  suggestions: string[];
  onInput: (value: string) => void;
  onSend: (text: string) => void;
}

/** Ghost's prose, rendered as Markdown (bold, lists, headings, links) in the
 * dialog voice. Links open in a new tab — light.gg god rolls, mostly. */
function GhostProse({ text }: { text: string }) {
  return (
    <div className="line ghost md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: (props) => <a {...props} target="_blank" rel="noreferrer" />,
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

function Diamond() {
  return (
    <svg className="diamond" width="10" height="10" viewBox="0 0 10 10" aria-hidden>
      <rect x="2.2" y="2.2" width="5.6" height="5.6" transform="rotate(45 5 5)" fill="currentColor" />
    </svg>
  );
}

function CircleGlyph() {
  return (
    <svg width="20" height="20" viewBox="0 0 20 20" aria-hidden>
      <circle cx="10" cy="10" r="8.6" fill="none" stroke="currentColor" strokeWidth="1.3" />
      <path d="M10 5.8v8.4M5.8 10h8.4" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" />
    </svg>
  );
}

export default function DialogPanel({ messages, busy, input, suggestions, onInput, onSend }: Props) {
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => {
    scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" });
  }, [messages, busy]);

  return (
    <aside className="dialog">
      <header className="dialog-head">
        <h2>Speak to Ghost</h2>
      </header>

      <div className="dialog-scroll" ref={scroller}>
        {messages.length === 0 && (
          <div className="dialog-intro">
            <p className="line ghost">
              Your Ghost hums to life, eye brightening as it turns to you.
              &ldquo;There you are, Guardian. Inventory, loadouts, builds — whatever
              you need, I&rsquo;m already on it.&rdquo;
            </p>
            <div className="options">
              {suggestions.map((s) => (
                <button key={s} className="option" onClick={() => onSend(s)}>
                  <Diamond />
                  {s}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((m) =>
          m.role === "user" ? (
            <div key={m.id} className="line user">
              <Diamond />
              <span>{m.text}</span>
            </div>
          ) : (
            <div key={m.id} className="turn">
              {m.lookups?.map((lk, i) => <LookupCard key={i} data={lk} />)}
              {m.text &&
                (m.error ? (
                  <p className="line ghost error">{m.text}</p>
                ) : (
                  <GhostProse text={m.text} />
                ))}
              {m.error && m.retry && (
                <button className="retry" onClick={() => onSend(m.retry!)} disabled={busy}>
                  ↻ Try again
                </button>
              )}
            </div>
          ),
        )}

        {busy && (
          <p className="line ghost thinking">
            Ghost&rsquo;s shell spins open as it works
            <span className="dots">
              <span>.</span>
              <span>.</span>
              <span>.</span>
            </span>
          </p>
        )}
      </div>

      <form
        className="dialog-composer"
        onSubmit={(e) => {
          e.preventDefault();
          onSend(input);
        }}
      >
        <input
          value={input}
          onChange={(e) => onInput(e.target.value)}
          placeholder="Speak, Guardian…"
          aria-label="Message Ghost"
          autoFocus
          spellCheck
        />
        <button type="submit" disabled={busy || !input.trim()}>
          <CircleGlyph />
          <span>Send</span>
        </button>
      </form>
    </aside>
  );
}
