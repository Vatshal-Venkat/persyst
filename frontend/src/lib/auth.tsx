import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { clearActiveConversation } from "./activeConversation";
import { ApiError, readCookie } from "./api/client";
import { auth } from "./api/endpoints";
import type { Me, Session } from "./api/types";

const RETRY_MS = 3000;

interface AuthState {
  me: Me | null;
  loading: boolean;
  /** Re-read /me (after login, password change, rename...). */
  refresh: () => Promise<Me | null>;
  /** Adopt a session returned by login/register/accept-invite. */
  adopt: (session: Session) => void;
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthState | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const retryTimer = useRef<number | undefined>(undefined);

  const refresh = useCallback(async (): Promise<Me | null> => {
    window.clearTimeout(retryTimer.current);
    // No CSRF cookie means no session was ever issued here: skip the guaranteed 401.
    if (!readCookie("persyst_csrf")) {
      setMe(null);
      setLoading(false);
      return null;
    }
    try {
      const value = await auth.me();
      setMe(value);
      setLoading(false);
      return value;
    } catch (e) {
      // Only the server saying the session is invalid signs the user out. An outage (API or
      // database down, network blip) keeps the session and retries instead of showing login.
      if (e instanceof ApiError && (e.status === 401 || e.status === 403)) {
        setMe(null);
        setLoading(false);
      } else {
        retryTimer.current = window.setTimeout(() => void refresh(), RETRY_MS);
      }
      return null;
    }
  }, []);

  useEffect(() => {
    void refresh();
    return () => window.clearTimeout(retryTimer.current);
  }, [refresh]);

  const adopt = useCallback((session: Session) => {
    setMe({ user: session.user, tenant: session.tenant });
    setLoading(false);
  }, []);

  const logout = useCallback(async () => {
    try {
      await auth.logout();
    } finally {
      clearActiveConversation();
      setMe(null);
    }
  }, []);

  const value = useMemo(() => ({ me, loading, refresh, adopt, logout }), [me, loading, refresh, adopt, logout]);
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error("useAuth outside AuthProvider");
  return ctx;
}

export function useIsAdmin(): boolean {
  return useAuth().me?.user.role === "admin";
}
