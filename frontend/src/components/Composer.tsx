import { useEffect, useRef, useState, type KeyboardEvent } from "react";

import "./Composer.css";
import { IconArrowRight, IconStop } from "./icons";

export function Composer({
  onSend,
  onStop,
  busy,
  disabled = false,
  placeholder = "Ask a question about your data…",
}: {
  onSend: (text: string) => void;
  onStop: () => void;
  busy: boolean;
  disabled?: boolean;
  placeholder?: string;
}) {
  const [text, setText] = useState("");
  const ref = useRef<HTMLTextAreaElement>(null);

  // Auto-grow up to ~8 lines.
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 200)}px`;
  }, [text]);

  const send = () => {
    const value = text.trim();
    if (!value || busy || disabled) return;
    onSend(value);
    setText("");
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      send();
    }
  };

  return (
    <footer className="composer-wrap">
      <div className="column">
        <div className={`composer${busy ? " is-waiting" : ""}`}>
          <textarea
            ref={ref}
            rows={1}
            value={text}
            placeholder={placeholder}
            aria-label="Your question"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKey}
            disabled={disabled}
            maxLength={4000}
          />
          {busy ? (
            <button type="button" className="send-btn" onClick={onStop} aria-label="Stop answering">
              <IconStop width={14} height={14} />
            </button>
          ) : (
            <button type="button" className="send-btn" onClick={send} disabled={!text.trim() || disabled} aria-label="Send">
              <IconArrowRight width={15} height={15} />
            </button>
          )}
        </div>
        <p className="composer-hint">Enter to send · Shift+Enter for a new line · every answer shows the query it ran</p>
      </div>
    </footer>
  );
}
