import { useEffect, useState } from "react";

import { Button, Checkbox, ErrorNote, Field, Modal, Notice, Segmented, TextArea, TextInput } from "../../components/ui/ui";
import { requests } from "../../lib/api/endpoints";
import { useAction } from "../../lib/useResource";

/** "Request a connector": our team is notified (Slack/email) the moment this is sent. */
export function RequestModal({
  open,
  onClose,
  initialName = "",
  onDone,
}: {
  open: boolean;
  onClose: () => void;
  initialName?: string;
  onDone?: () => void;
}) {
  const [form, setForm] = useState({ tool_name: initialName, docs_url: "", use_case: "", urgency: "normal" as "low" | "normal" | "high", using_workaround: false });
  const [sent, setSent] = useState(false);
  const action = useAction(requests.create);
  useEffect(() => {
    if (open) {
      setForm((f) => ({ ...f, tool_name: initialName }));
      setSent(false);
    }
  }, [open, initialName]);

  return (
    <Modal
      open={open}
      onClose={onClose}
      title="Request a connector"
      footer={
        sent ? (
          <Button variant="primary" onClick={onClose}>
            Done
          </Button>
        ) : (
          <>
            <Button onClick={onClose}>Cancel</Button>
            <Button
              variant="primary"
              busy={action.pending}
              disabled={form.tool_name.trim().length < 2}
              onClick={async () => {
                const ok = await action.run({
                  tool_name: form.tool_name,
                  docs_url: form.docs_url.trim() || null,
                  use_case: form.use_case.trim() || null,
                  urgency: form.urgency,
                  using_workaround: form.using_workaround,
                });
                if (ok) {
                  setSent(true);
                  onDone?.();
                }
              }}
            >
              Send request
            </Button>
          </>
        )
      }
    >
      {sent ? (
        <Notice>
          Sent. The Persyst team has been notified. You'll get a notification here (and an email) when the status changes.
        </Notice>
      ) : (
        <>
          <ErrorNote error={action.error && !action.error.fields.length ? action.error : null} />
          <Field label="Tool name" htmlFor="rq-name" error={action.error?.fieldError("tool_name")}>
            <TextInput id="rq-name" value={form.tool_name} onChange={(e) => setForm({ ...form, tool_name: e.target.value })} autoFocus placeholder="e.g. Zendesk" />
          </Field>
          <Field label="Docs or website" htmlFor="rq-url" error={action.error?.fieldError("docs_url")}>
            <TextInput id="rq-url" value={form.docs_url} onChange={(e) => setForm({ ...form, docs_url: e.target.value })} placeholder="https://" />
          </Field>
          <Field label="What would you ask about it?" htmlFor="rq-use">
            <TextArea id="rq-use" value={form.use_case} onChange={(e) => setForm({ ...form, use_case: e.target.value })} placeholder="e.g. Ticket volume by priority each week" />
          </Field>
          <Field label="Urgency">
            <Segmented
              id="rq-urgency"
              label="Urgency"
              value={form.urgency}
              onChange={(v) => setForm({ ...form, urgency: v })}
              options={[
                { value: "low", label: "Low" },
                { value: "normal", label: "Normal" },
                { value: "high", label: "High" },
              ]}
            />
          </Field>
          <Checkbox
            checked={form.using_workaround}
            onChange={(v) => setForm({ ...form, using_workaround: v })}
            label="I've set it up as a custom connector in the meantime"
          />
        </>
      )}
    </Modal>
  );
}
