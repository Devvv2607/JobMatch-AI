"use client";

/**
 * Where the profile and the saved / not-for-me marks live right now:
 *
 * - `browser`: signed out. They stay in this browser's localStorage, as in 5a.
 * - `account`: signed in. They are read from and written to the API (stored encrypted
 *   on the server), with the access token held here.
 * - `pending`: the session is still being restored on page load. Nothing is read yet,
 *   so a signed-in user never sees this browser's copy flash first. The app starts here
 *   (app/providers.tsx); without that (tests of single screens) it starts in `browser`.
 *
 * `AccountSync` (components/account-sync.tsx) switches the mode when the session changes.
 * The stores (lib/profile/store.ts, lib/feedback.ts) read it on every call.
 */
export type Mode =
  | { kind: "pending" }
  | { kind: "browser" }
  | { kind: "account"; userId: string; accessToken: string };

let mode: Mode = { kind: "browser" };
const listeners = new Set<(next: Mode, previous: Mode) => void>();

export function currentMode(): Mode {
  return mode;
}

export function setMode(next: Mode) {
  const previous = mode;
  mode = next;
  listeners.forEach((listener) => listener(next, previous));
}

/** Called whenever the mode changes (a new token for the same user counts). */
export function onModeChange(listener: (next: Mode, previous: Mode) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function authHeaders(): Record<string, string> {
  return mode.kind === "account" ? { Authorization: `Bearer ${mode.accessToken}` } : {};
}

export function sameUser(a: Mode, b: Mode): boolean {
  return a.kind === "account" && b.kind === "account" && a.userId === b.userId;
}
