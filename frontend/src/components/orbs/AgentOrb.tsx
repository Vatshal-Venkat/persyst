/**
 * The in-progress indicator shown while the agent is working through a question: one
 * purpose-built look per phase, from `@yogesharc/thinking-orbs` (thinkingorbs.com).
 *
 * The signature metaball orb (`ThinkingOrbs`) stays the one used at rest (the empty-state
 * hero, the auth screens): this component is only for the moods that glide through while a
 * question is being answered, which used to re-target the metaball's continuous physics
 * every time the phase changed (mid-flight jitter/noise never settling before the next
 * change landed, breaking the shape). Each look here is pre-authored per state instead, so
 * switching phases mid-answer can't do that.
 */
import { Orb, type OrbLook, type OrbState, type OrbVariant } from "@yogesharc/thinking-orbs";

import { prefersReducedMotion } from "../../lib/theme";
import type { Mood } from "./moods";
import "./AgentOrb.css";

// A typed pair (not {state, variant} picked apart): OrbLook is a union keyed by state, so
// building each one through this generic keeps state and its variant correlated. Spread it
// whole into <Orb/>; reading `.state`/`.variant` back out would widen to the full union and
// no longer type-check against a single Orb overload.
function look<S extends OrbState>(state: S, variant?: OrbVariant<S>): OrbLook {
  return { state, variant } as OrbLook;
}

const LOOK: Record<Mood, OrbLook> = {
  idle: look("idle"),
  calm: look("reasoning"), // thinking it through
  read: look("searching"), // reading the schema
  check: look("working"), // validating the query
  query: look("using", "tap"), // running it against the source
  retry: look("retrying"), // fixing and trying again
  verify: look("reasoning", "twins"), // double-checking the result
  write: look("background"), // composing the answer
  flow: look("compacting", "fuse"), // merging multiple sources
};

export function AgentOrb({ mood, caption, size = 52 }: { mood: Mood; caption?: string; size?: number }) {
  return (
    <div className="agent-orb">
      <div className="agent-orb-halo" />
      <Orb
        {...LOOK[mood]}
        size={size}
        paused={prefersReducedMotion()}
        label={caption}
        className="agent-orb-mark"
      />
      {caption !== undefined && (
        <div className="agent-orb-caption" role="status" aria-live="polite">
          <span key={caption} className="agent-orb-caption-text">
            {caption}
            <span className="agent-orb-dots" aria-hidden="true">
              <i>.</i>
              <i>.</i>
              <i>.</i>
            </span>
          </span>
        </div>
      )}
    </div>
  );
}
