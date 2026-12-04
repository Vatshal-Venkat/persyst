import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { getActiveConversation, setActiveConversation } from "../../lib/activeConversation";
import { ApiError } from "../../lib/api/client";
import { auth, chat } from "../../lib/api/endpoints";
import { AuthProvider, useAuth } from "../../lib/auth";
import { useChat } from "./useChat";

let location = "";
function Spy() {
  location = useLocation().pathname;
  return null;
}

function harness(path: string) {
  return ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={[path]}>
      <Spy />
      {children}
    </MemoryRouter>
  );
}

beforeEach(() => sessionStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("conversation continuity", () => {
  it("returning to Ask resumes this tab's conversation", async () => {
    setActiveConversation("c1");
    renderHook(() => useChat(undefined), { wrapper: harness("/") });
    await waitFor(() => expect(location).toBe("/c/c1"));
  });

  it("starts fresh when the tab has no conversation", () => {
    const { result } = renderHook(() => useChat(undefined), { wrapper: harness("/") });
    expect(location).toBe("/");
    expect(result.current.exchanges).toEqual([]);
  });

  it("remembers a conversation once it is opened", async () => {
    vi.spyOn(chat, "messages").mockResolvedValue([]);
    renderHook(() => useChat("c2"), { wrapper: harness("/c/c2") });
    await waitFor(() => expect(getActiveConversation()).toBe("c2"));
  });

  it("forgets a deleted conversation and starts fresh", async () => {
    setActiveConversation("gone");
    vi.spyOn(chat, "messages").mockRejectedValue(new ApiError(404, "not_found", "Not found"));
    renderHook(() => useChat("gone"), { wrapper: harness("/c/gone") });
    await waitFor(() => expect(location).toBe("/"));
    expect(getActiveConversation()).toBeNull();
  });

  it("shows a retryable error instead of leaving when loading fails", async () => {
    const messages = vi.spyOn(chat, "messages").mockRejectedValueOnce(new TypeError("Failed to fetch")).mockResolvedValueOnce([]);
    const { result } = renderHook(() => useChat("c3"), { wrapper: harness("/c/c3") });
    await waitFor(() => expect(result.current.loadError).toMatch(/reach Persyst/));
    expect(location).toBe("/c/c3");
    act(() => result.current.retryLoad());
    await waitFor(() => expect(result.current.loadError).toBeNull());
    expect(messages).toHaveBeenCalledTimes(2);
  });
});

describe("session survives outages", () => {
  function Who() {
    const { me, loading } = useAuth();
    return <span>{loading ? "loading" : me ? "signed-in" : "signed-out"}</span>;
  }
  const me = { user: { id: "u", role: "admin", full_name: "A B" }, tenant: { id: "t" } } as never;

  beforeEach(() => {
    document.cookie = "persyst_csrf=x";
  });
  afterEach(() => {
    document.cookie = "persyst_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT";
    vi.useRealTimers();
  });

  it("keeps the user signed in while the server is unreachable, then recovers", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.spyOn(auth, "me").mockRejectedValueOnce(new TypeError("Failed to fetch")).mockResolvedValueOnce(me);
    render(
      <AuthProvider>
        <Who />
      </AuthProvider>,
    );
    await act(async () => {
      await Promise.resolve();
    });
    expect(screen.getByText("loading")).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100);
    });
    await waitFor(() => expect(screen.getByText("signed-in")).toBeTruthy());
  });

  it("signs out on a real 401", async () => {
    vi.spyOn(auth, "me").mockRejectedValue(new ApiError(401, "unauthorized", "Sign in"));
    render(
      <AuthProvider>
        <Who />
      </AuthProvider>,
    );
    await waitFor(() => expect(screen.getByText("signed-out")).toBeTruthy());
  });
});
