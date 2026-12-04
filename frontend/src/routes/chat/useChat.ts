import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router";

import { clearActiveConversation, getActiveConversation, setActiveConversation } from "../../lib/activeConversation";
import { ApiError } from "../../lib/api/client";
import { chat } from "../../lib/api/endpoints";
import { streamPost } from "../../lib/api/sse";
import { applyEvent, exchangesFromHistory, newAnswer, type Exchange } from "./state";

export function useChat(conversationId: string | undefined) {
  const navigate = useNavigate();
  const [exchanges, setExchanges] = useState<Exchange[]>([]);
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const [busy, setBusy] = useState(false);
  const abortRef = useRef<AbortController | null>(null);
  // A conversation we just created and navigated to: don't reload it over the live stream.
  const createdHere = useRef<string | null>(null);

  useEffect(() => {
    setLoadError(null);
    if (!conversationId) {
      // Coming back to Ask (e.g. from Connect) resumes this tab's conversation.
      const active = getActiveConversation();
      if (active) {
        navigate(`/c/${active}`, { replace: true });
        return;
      }
      setExchanges([]);
      return;
    }
    setActiveConversation(conversationId);
    if (createdHere.current === conversationId) return;
    let alive = true;
    setLoadingHistory(true);
    chat
      .messages(conversationId)
      .then((msgs) => alive && setExchanges(exchangesFromHistory(msgs)))
      .catch((err: unknown) => {
        if (!alive) return;
        if (err instanceof ApiError && err.status === 404) {
          // Deleted or not ours: forget it and start fresh.
          clearActiveConversation();
          navigate("/", { replace: true });
          return;
        }
        setExchanges([]);
        setLoadError(err instanceof ApiError ? err.message : "Couldn't reach Persyst. Check your connection.");
      })
      .finally(() => alive && setLoadingHistory(false));
    return () => {
      alive = false;
    };
  }, [conversationId, navigate, attempt]);

  const retryLoad = useCallback(() => setAttempt((n) => n + 1), []);

  useEffect(() => () => abortRef.current?.abort(), []);

  const update = (key: string, fn: (e: Exchange) => Exchange) =>
    setExchanges((list) => list.map((e) => (e.key === key ? fn(e) : e)));

  const send = useCallback(
    async (text: string, sourceIds: string[]) => {
      const question = text.trim();
      if (!question || busy) return;
      setBusy(true);
      const key = `local-${Date.now()}`;
      setExchanges((list) => [...list, { key, question, answer: newAnswer() }]);
      const controller = new AbortController();
      abortRef.current = controller;
      try {
        let id = conversationId;
        if (!id) {
          id = (await chat.create()).id;
          createdHere.current = id;
          setActiveConversation(id);
          navigate(`/c/${id}`, { replace: true });
        }
        await streamPost(
          `/conversations/${id}/messages`,
          { text: question, source_ids: sourceIds.length ? sourceIds : null },
          (ev) => update(key, (e) => ({ ...e, answer: applyEvent(e.answer, ev.event, ev.data) })),
          controller.signal,
        );
        // Stream ended without "done" (network cut): don't leave it spinning.
        update(key, (e) =>
          e.answer.status === "streaming" ? { ...e, answer: { ...e.answer, status: "error", error: "The connection was interrupted.", mood: "idle" } } : e,
        );
      } catch (err) {
        const aborted = controller.signal.aborted;
        const message = err instanceof ApiError ? err.message : "Couldn't reach Persyst. Check your connection.";
        update(key, (e) => ({
          ...e,
          answer: { ...e.answer, status: aborted ? "cancelled" : "error", error: aborted ? undefined : message, mood: "idle" },
        }));
      } finally {
        abortRef.current = null;
        setBusy(false);
      }
    },
    [busy, conversationId, navigate],
  );

  const stop = useCallback(() => abortRef.current?.abort(), []);

  return { exchanges, send, stop, busy, loadingHistory, loadError, retryLoad };
}
