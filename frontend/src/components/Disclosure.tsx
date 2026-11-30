import { AnimatePresence, motion } from "motion/react";
import { useId, useState, type ReactNode } from "react";

import { IconChevron } from "./icons";
import "./Disclosure.css";

export interface DisclosureItem {
  key: string;
  label: string;
  count?: string | number;
  panel: () => ReactNode;
}

/** Hairline bar of text buttons; each opens a panel below with a height/opacity animation. */
export function Disclosure({ items }: { items: DisclosureItem[] }) {
  const [open, setOpen] = useState<string | null>(null);
  const base = useId();
  if (!items.length) return null;
  const current = items.find((i) => i.key === open);
  return (
    <div className="disclosure">
      <div className="disclosure-bar">
        {items.map((item) => {
          const isOpen = item.key === open;
          return (
            <button
              key={item.key}
              type="button"
              className="disclosure-btn"
              aria-expanded={isOpen}
              aria-controls={`${base}-${item.key}`}
              onClick={() => setOpen(isOpen ? null : item.key)}
            >
              <span className="disclosure-label">{item.label}</span>
              {item.count !== undefined && <span className="disclosure-count tabular">{item.count}</span>}
              <IconChevron width={11} height={11} className={`disclosure-chevron${isOpen ? " is-open" : ""}`} />
            </button>
          );
        })}
      </div>
      <AnimatePresence initial={false} mode="wait">
        {current && (
          <motion.div
            key={current.key}
            id={`${base}-${current.key}`}
            className="disclosure-panel"
            initial={{ height: 0, opacity: 0 }}
            animate={{ height: "auto", opacity: 1 }}
            exit={{ height: 0, opacity: 0 }}
            transition={{ duration: 0.32, ease: [0.22, 1, 0.36, 1] }}
          >
            <div className="disclosure-panel-inner">{current.panel()}</div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
