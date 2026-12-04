/** The conversation this tab is in. sessionStorage: survives Ask <-> Connect and reloads,
 * ends when the tab closes, so a fresh visit starts a new conversation. */
const KEY = "persyst.activeConversation";

export function getActiveConversation(): string | null {
  try {
    return sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function setActiveConversation(id: string): void {
  try {
    sessionStorage.setItem(KEY, id);
  } catch {
    /* storage unavailable: continuity is best-effort */
  }
}

export function clearActiveConversation(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    /* storage unavailable */
  }
}
