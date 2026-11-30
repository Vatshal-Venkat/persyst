import { useEffect } from "react";

import { useScroller } from "../lib/smoothScroll";
import type { Exchange } from "../routes/chat/state";
import { AnswerCard } from "./AnswerCard";
import "./Conversation.css";

export function Conversation({ exchanges, onOption }: { exchanges: Exchange[]; onOption: (text: string) => void }) {
  const scroller = useScroller();
  const last = exchanges[exchanges.length - 1];
  // Follow the newest exchange as it grows (Lenis glides there).
  useEffect(() => {
    scroller.scrollTo("bottom");
  }, [exchanges.length, last?.answer.text.length, last?.answer.executions.length, last?.answer.status, scroller]);

  return (
    <div className="conversation">
      {exchanges.map((e, i) => (
        <section key={e.key} className="exchange" aria-label={`Question ${i + 1}`}>
          <div className="question">
            <div className="micro">You</div>
            <p className="question-text">{e.question}</p>
          </div>
          <AnswerCard answer={e.answer} onOption={i === exchanges.length - 1 ? onOption : undefined} />
        </section>
      ))}
    </div>
  );
}
