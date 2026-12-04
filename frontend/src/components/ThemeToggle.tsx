import { AnimatePresence, motion } from "motion/react";

import { useTheme } from "../lib/theme";
import { IconMoon, IconSun } from "./icons";
import { IconButton } from "./ui/ui";

export function ThemeToggle() {
  const [theme, toggle] = useTheme();
  return (
    <IconButton
      label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"}
      onClick={(e) => {
        const r = e.currentTarget.getBoundingClientRect();
        toggle({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
      }}
    >
      {/* Sun and moon swap with a turn, so the icon moves with the reveal. */}
      <AnimatePresence mode="popLayout" initial={false}>
        <motion.span
          key={theme}
          style={{ display: "inline-grid" }}
          initial={{ rotate: -90, scale: 0.4, opacity: 0 }}
          animate={{ rotate: 0, scale: 1, opacity: 1 }}
          exit={{ rotate: 90, scale: 0.4, opacity: 0 }}
          transition={{ type: "spring", stiffness: 380, damping: 26 }}
        >
          {theme === "dark" ? <IconSun /> : <IconMoon />}
        </motion.span>
      </AnimatePresence>
    </IconButton>
  );
}
