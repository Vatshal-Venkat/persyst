import { motion } from "motion/react";
import { useState } from "react";

import { queryLabel } from "../lib/engines";
import { plural, seconds } from "../lib/format";
import { Markdown } from "../lib/markdown";
import { prefersReducedMotion } from "../lib/theme";
import type { AnswerView } from "../routes/chat/state";
import "./AnswerCard.css";
import { CodePanel, TablePanel, TimelinePanel } from "./details/details";
import { Disclosure, type DisclosureItem } from "./Disclosure";
import { AgentOrb } from "./orbs/AgentOrb";
import { Chip } from "./ui/ui";

const RISE = {
  hidden: { opacity: 0, y: 8, filter: "blur(6px)" },
  show: { opacity: 1, y: 0, filter: "blur(0px)" },
};

function orbKind(a: AnswerView): string {
  if (a.status === "error" || a.status === "cancelled") return "answer-orb-error";
  if (a.status === "refused" || a.status === "clarify") return "answer-orb-hollow";
  return "answer-orb-filled";
}

export function AnswerCard({ answer, onOption }: { answer: AnswerView; onOption?: (text: string) => void }) {
  const streaming = answer.status === "streaming";
  const waiting = streaming && !answer.text;
  // Once the user picks a clarifying option, every option (including the one picked) locks:
  // the question has moved on, so re-clicking shouldn't resend it.
  const [pickedOption, setPickedOption] = useState<string | null>(null);
  const reduced = prefersReducedMotion();
  const ok = answer.executions.filter((e) => e.status === "ok");
  const rowTotal = ok.reduce((n, e) => n + e.rowCount, 0);
  const sourceNames = [...new Set(answer.executions.map((e) => e.sourceName).filter(Boolean))];
  const unverified =
    answer.status === "complete" && !!answer.text && ok.length === 0 && /\d/.test(answer.text);

  const items: DisclosureItem[] = [];
  if (answer.executions.length) {
    items.push({ key: "query", label: queryLabel(answer.executions.map((e) => e.query)), count: answer.executions.length, panel: () => <CodePanel executions={answer.executions} /> });
  }
  if (ok.length) {
    items.push({ key: "table", label: "Table", count: plural(rowTotal, "row"), panel: () => <TablePanel executions={ok} /> });
  }
  if (answer.timeline.length && !streaming) {
    items.push({ key: "timeline", label: "Timeline", panel: () => <TimelinePanel steps={answer.timeline} total={answer.durationMs} /> });
  }

  const meta: string[] = [];
  if (sourceNames.length) meta.push(sourceNames.join(", "));
  if (ok.length) meta.push(plural(rowTotal, "row"));
  if (answer.durationMs && !streaming) meta.push(seconds(answer.durationMs));

  return (
    <div className={`answer${streaming ? " answer-streaming" : ""}`}>
      <div className="answer-orb-col">
        {!waiting && <span className={`answer-orb ${orbKind(answer)}`} aria-hidden="true" />}
      </div>
      <motion.div
        className="answer-body"
        initial={answer.fromHistory || reduced ? false : "hidden"}
        animate="show"
        variants={{ show: { transition: { staggerChildren: 0.07 } } }}
      >
        {waiting && (
          <div className="answer-thinking">
            <AgentOrb mood={answer.mood} caption={answer.caption} />
          </div>
        )}

        {answer.notices.map((n, i) => (
          <motion.div key={`n${i}`} variants={RISE} className="answer-notice" role="status">
            {n}
          </motion.div>
        ))}

        {answer.understoodAs && (
          <motion.div variants={RISE} className="answer-understood">
            <span className="micro">Understood as</span> <span>{answer.understoodAs}</span>
          </motion.div>
        )}

        {answer.text && (
          <motion.div variants={RISE}>
            <Markdown
              text={answer.text}
              words={!answer.fromHistory && !reduced}
              className={`answer-text${answer.fromHistory ? "" : " reveal"}${streaming ? " live" : ""}`}
            />
          </motion.div>
        )}

        {streaming && answer.text && (
          <div className="answer-live-caption" role="status">
            <span className="micro">{answer.caption}</span>
          </div>
        )}

        {answer.error && (
          <motion.div variants={RISE} className="answer-warning" role="status">
            {answer.error}
          </motion.div>
        )}
        {answer.status === "cancelled" && !answer.error && !answer.text && (
          <div className="answer-warning">Stopped.</div>
        )}
        {unverified && (
          <motion.div variants={RISE} className="answer-warning" role="status">
            This answer isn't backed by a query result. Check the numbers before relying on them.
          </motion.div>
        )}

        {answer.clarify && (
          <motion.div variants={RISE} className="answer-clarify">
            {answer.clarify.options.map((o) => (
              <Chip
                key={o}
                active={pickedOption === o}
                disabled={!onOption || pickedOption !== null}
                onClick={() => {
                  setPickedOption(o);
                  onOption?.(o);
                }}
              >
                {o}
              </Chip>
            ))}
          </motion.div>
        )}

        {meta.length > 0 && !streaming && (
          <motion.div variants={RISE} className="answer-meta tabular">
            {meta.map((m, i) => (
              <span key={i}>
                {i > 0 && <span className="answer-meta-sep"> · </span>}
                {m}
              </span>
            ))}
          </motion.div>
        )}

        {items.length > 0 && (
          <motion.div variants={RISE}>
            <Disclosure items={items} />
          </motion.div>
        )}
      </motion.div>
    </div>
  );
}
