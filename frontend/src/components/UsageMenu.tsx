import { useState } from "react";
import { Link } from "react-router";

import { chat } from "../lib/api/endpoints";
import type { Usage } from "../lib/api/types";
import { compact } from "../lib/format";
import { IconUsage } from "./icons";
import { Dropdown, IconButton } from "./ui/ui";

export function UsageMenu() {
  const [usage, setUsage] = useState<Usage>();
  return (
    <Dropdown
      width={280}
      trigger={({ open, toggle }) => (
        <IconButton
          label="Usage and limits"
          aria-expanded={open}
          onClick={() => {
            toggle();
            if (!open) void chat.usage().then(setUsage).catch(() => undefined);
          }}
        >
          <IconUsage />
        </IconButton>
      )}
    >
      {(close) => (
        <div className="panel-section">
          <div className="section-title">AI usage this month</div>
          {usage ? (
            <>
              <div className="usage-big" style={{ marginTop: 8 }}>
                {usage.used_percent}%
              </div>
              <div className="usage-bar" aria-hidden="true">
                <span style={{ width: `${Math.min(100, usage.used_percent)}%` }} />
              </div>
              <div className="muted tabular" style={{ fontSize: 12 }}>
                {compact(usage.input_tokens + usage.output_tokens)} of {compact(usage.quota_tokens)} tokens · ${usage.cost_usd}
              </div>
              <div style={{ marginTop: 12 }}>
                <Link to="/connect/usage" onClick={close} style={{ fontSize: 12.5 }}>
                  Full usage
                </Link>
              </div>
            </>
          ) : (
            <div className="muted" style={{ fontSize: 12.5, marginTop: 6 }}>
              Loading…
            </div>
          )}
        </div>
      )}
    </Dropdown>
  );
}
