import { useTheme } from "../lib/theme";
import { IconMoon, IconSun } from "./icons";
import { IconButton } from "./ui/ui";

export function ThemeToggle() {
  const [theme, toggle] = useTheme();
  return (
    <IconButton label={theme === "dark" ? "Switch to light theme" : "Switch to dark theme"} onClick={toggle}>
      {theme === "dark" ? <IconSun /> : <IconMoon />}
    </IconButton>
  );
}
