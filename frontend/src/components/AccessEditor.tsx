import { useEffect, useState } from "react";

import { users as usersApi } from "../lib/api/endpoints";
import type { Access, User } from "../lib/api/types";
import { Button, Checkbox, Segmented } from "./ui/ui";

export function AccessEditor({
  initial,
  onSave,
  saving,
  saveLabel = "Save access",
}: {
  initial: Access;
  onSave: (value: { scope: "all" | "users"; user_ids: string[] }) => void;
  saving: boolean;
  saveLabel?: string;
}) {
  const [scope, setScope] = useState<"all" | "users">(initial.scope);
  const [ids, setIds] = useState<string[]>(initial.user_ids);
  const [people, setPeople] = useState<User[]>([]);
  useEffect(() => {
    usersApi.list().then(setPeople).catch(() => setPeople([]));
  }, []);
  const members = people.filter((u) => u.status === "active");

  return (
    <div className="stack" style={{ gap: 18 }}>
      <div>
        <Segmented
          id="access-scope"
          label="Who can use this source"
          value={scope}
          onChange={setScope}
          options={[
            { value: "all", label: "All members" },
            { value: "users", label: "Selected people" },
          ]}
        />
        <p className="muted" style={{ fontSize: 13, marginTop: 10 }}>
          {scope === "all"
            ? "Everyone in your company can ask questions answered from this source. Admins always can."
            : "Only the people you select (and admins) can use this source."}
        </p>
      </div>
      {scope === "users" && (
        <div className="stack" style={{ gap: 10 }}>
          {members.map((u) => (
            <Checkbox
              key={u.id}
              checked={ids.includes(u.id)}
              onChange={(v) => setIds((x) => (v ? [...x, u.id] : x.filter((i) => i !== u.id)))}
              label={
                <span>
                  {u.full_name} <span className="muted">@{u.username}{u.role === "admin" ? " · admin" : ""}</span>
                </span>
              }
            />
          ))}
        </div>
      )}
      <div>
        <Button variant="primary" busy={saving} onClick={() => onSave({ scope, user_ids: scope === "users" ? ids : [] })}>
          {saveLabel}
        </Button>
      </div>
    </div>
  );
}
