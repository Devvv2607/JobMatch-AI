"use client";

import { profileFingerprint, type StoredProfile } from "../profile/model";

/**
 * Moving the browser profile into the account, on sign-in (owner decisions, 2026-12-03):
 *
 * - Browser profile, account has none: offer to save it to the account.
 * - Both, and different: show both and let the user choose. Never merged silently.
 * - The prompt is shown once per distinct browser profile: the answer is recorded with a
 *   hash of the browser copy, and it comes back only if that copy changes.
 *
 * The browser copy is removed only after the server has saved it. When the user keeps
 * the account's copy, the browser copy stays: signed out, this browser keeps using it.
 */
export const DECISIONS_KEY = "jobmatch.migration.v1";

export type Choice = "browser" | "account" | "not_now" | "same";
export type Decision = { hash: string; choice: Choice; at: string };

export type Plan =
  | { kind: "none" }
  /** Same answers in both places: recorded, nothing to ask. */
  | { kind: "same"; hash: string }
  | { kind: "offer"; hash: string; browser: StoredProfile }
  | { kind: "choose"; hash: string; browser: StoredProfile; account: StoredProfile };

/** FNV-1a, 64-bit, as hex. Change detection only: never a security boundary. */
export function hashText(text: string): string {
  let hash = 0xcbf29ce484222325n;
  const bytes = new TextEncoder().encode(text);
  for (const byte of bytes) {
    hash ^= BigInt(byte);
    hash = (hash * 0x100000001b3n) & 0xffffffffffffffffn;
  }
  return hash.toString(16).padStart(16, "0");
}

export function profileHash(stored: StoredProfile): string {
  return hashText(profileFingerprint(stored));
}

function readAll(): Record<string, Decision> {
  try {
    const raw = window.localStorage.getItem(DECISIONS_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? (parsed as Record<string, Decision>) : {};
  } catch {
    return {};
  }
}

export function readDecision(userId: string): Decision | null {
  const decision = readAll()[userId];
  return decision && typeof decision.hash === "string" ? decision : null;
}

export function recordDecision(userId: string, hash: string, choice: Choice, now: Date = new Date()) {
  try {
    window.localStorage.setItem(
      DECISIONS_KEY,
      JSON.stringify({ ...readAll(), [userId]: { hash, choice, at: now.toISOString() } }),
    );
  } catch {
    // Storage blocked: the prompt may come back next time, which is safe.
  }
}

/**
 * What to do for this user, given the browser's copy and the account's (null when there
 * is none). A recorded decision for the same browser copy means nothing to ask.
 */
export function planMigration(userId: string, browser: StoredProfile | null, account: StoredProfile | null): Plan {
  if (!browser) return { kind: "none" };
  const hash = profileHash(browser);
  if (readDecision(userId)?.hash === hash) return { kind: "none" };
  if (!account) return { kind: "offer", hash, browser };
  if (profileFingerprint(account) === profileFingerprint(browser)) return { kind: "same", hash };
  return { kind: "choose", hash, browser, account };
}
