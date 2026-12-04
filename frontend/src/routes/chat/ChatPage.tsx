import { useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";

import { Composer } from "../../components/Composer";
import { Conversation } from "../../components/Conversation";
import { EmptyState } from "../../components/EmptyState";
import { HistoryMenu } from "../../components/HistoryMenu";
import { SourcePicker } from "../../components/SourcePicker";
import { TopBar } from "../../components/TopBar";
import { Button, Loading, Notice } from "../../components/ui/ui";
import { clearActiveConversation } from "../../lib/activeConversation";
import { sources as sourcesApi } from "../../lib/api/endpoints";
import { useAuth } from "../../lib/auth";
import { SmoothScroll } from "../../lib/smoothScroll";
import { useResource } from "../../lib/useResource";
import { useChat } from "./useChat";

const EXAMPLES = [
  "How many orders did we have last month?",
  "Who are our top 10 customers by revenue?",
  "Show revenue by region this year",
  "Which products sell best?",
];

export function ChatPage() {
  const { conversationId } = useParams();
  const { me } = useAuth();
  const sources = useResource(() => sourcesApi.list(), []);
  const [selected, setSelected] = useState<string[]>([]);
  const { exchanges, send, stop, busy, loadingHistory, loadError, retryLoad } = useChat(conversationId);
  const mainRef = useRef<HTMLElement>(null);
  const navigate = useNavigate();
  const startNew = () => {
    clearActiveConversation();
    navigate("/");
  };

  const ask = (text: string) => void send(text, selected);
  const available = (sources.data ?? []).filter((s) => s.status === "connected");
  const firstName = me?.user.full_name.split(" ")[0];

  return (
    <div className="shell">
      <TopBar
        mode="ask"
        center={<SourcePicker sources={available} selected={selected} onChange={setSelected} />}
        actions={<HistoryMenu currentId={conversationId} />}
      />
      <main className="shell-main" ref={mainRef}>
        <SmoothScroll wrapper={mainRef}>
          <div className="column" style={{ minHeight: "100%" }}>
            {loadingHistory ? (
              <Loading label="Loading conversation" />
            ) : loadError ? (
              <div className="stack" style={{ paddingTop: 48, gap: 12, alignItems: "flex-start" }}>
                <Notice tone="warning">Couldn't open this conversation. {loadError}</Notice>
                <div className="row" style={{ gap: 8 }}>
                  <Button onClick={retryLoad}>Retry</Button>
                  <Button onClick={startNew}>New conversation</Button>
                </div>
              </div>
            ) : exchanges.length ? (
              <Conversation exchanges={exchanges} onOption={ask} />
            ) : (
              <EmptyState
                name={firstName}
                examples={EXAMPLES}
                hasSources={sources.loading || available.length > 0}
                sources={available.map((s) => ({ id: s.id, name: s.name }))}
                onExample={ask}
              />
            )}
          </div>
        </SmoothScroll>
      </main>
      <Composer onSend={ask} onStop={stop} busy={busy} />
    </div>
  );
}
