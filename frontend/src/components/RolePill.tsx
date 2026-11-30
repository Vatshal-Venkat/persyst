import { Segmented } from "./ui/ui";

export type Mode = "ask" | "connect";

/** The top-bar mode toggle. Admins see Ask / Connect; the ink pill slides between them. */
export function RolePill({ mode, onChange }: { mode: Mode; onChange: (mode: Mode) => void }) {
  return (
    <Segmented
      id="mode"
      label="Mode"
      value={mode}
      onChange={onChange}
      options={[
        { value: "ask", label: "Ask" },
        { value: "connect", label: "Connect" },
      ]}
    />
  );
}
