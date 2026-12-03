"use client";

import { useSyncExternalStore } from "react";

import { currentMode, authHeaders, onModeChange, sameUser } from "../account/mode";
import { api, networkError, toApiError, type ApiError } from "../api";
import type { components } from "../api-types";
import { clearBrowserFeedback, resetAccountFeedback } from "../feedback";
import { readStoredProfile, type StoredProfile } from "./model";

/** Signed out, the profile lives in this browser under this key (a version 1 or 2 record). */
export const PROFILE_KEY = "jobmatch.profile.v1";

export type DeletionReport = components["schemas"]["DeletionReport"];

export type ProfileState =
  | { status: "empty" }
  | { status: "ready"; stored: StoredProfile }
  /**
   * Something is stored but can't be read: browser storage blocked, a damaged browser
   * copy, or (signed in) the account's copy couldn't be loaded.
   */
  | { status: "error"; reason: "unreadable" | "damaged" | "server" };

const listeners = new Set<() => void>();
const EMPTY: ProfileState = { status: "empty" };

function notify() {
  listeners.forEach((listener) => listener());
}

// ---- This browser (signed out) --------------------------------------------------------

let browserCache: { raw: string | null | undefined; value: ProfileState } = { raw: undefined, value: EMPTY };

/** The cache key after a storage error: matches no real value, so the next read starts over. */
const UNREADABLE = "\u0000unreadable";

export function readBrowserProfile(): ProfileState {
  if (typeof window === "undefined") return EMPTY;
  let raw: string | null;
  try {
    raw = window.localStorage.getItem(PROFILE_KEY);
  } catch {
    if (browserCache.raw !== UNREADABLE)
      browserCache = { raw: UNREADABLE, value: { status: "error", reason: "unreadable" } };
    return browserCache.value;
  }
  if (raw === browserCache.raw) return browserCache.value;
  let value: ProfileState = EMPTY;
  if (raw) {
    try {
      // A 5a (version 1) record is read as version 2; it is rewritten on the next save.
      const stored = readStoredProfile(JSON.parse(raw));
      value = stored ? { status: "ready", stored } : { status: "error", reason: "damaged" };
    } catch {
      value = { status: "error", reason: "damaged" };
    }
  }
  browserCache = { raw, value };
  return value;
}

/** False when the browser refused (storage full or blocked); the caller says so. */
export function writeBrowserProfile(stored: StoredProfile): boolean {
  try {
    window.localStorage.setItem(PROFILE_KEY, JSON.stringify(stored));
  } catch {
    return false;
  }
  notify();
  return true;
}

export function removeBrowserProfile(): boolean {
  let ok = true;
  try {
    window.localStorage.removeItem(PROFILE_KEY);
  } catch {
    ok = false;
  }
  notify();
  return ok;
}

// ---- The account (signed in) ----------------------------------------------------------

/** null while the account's profile is loading. */
let accountState: ProfileState | null = null;
let accountLoad: Promise<ProfileState> | null = null;

/** Loads (or reloads) the signed-in user's profile from the API. */
export function loadAccountProfile(): Promise<ProfileState> {
  const mode = currentMode();
  if (mode.kind !== "account") return Promise.resolve(readBrowserProfile());
  accountLoad ??= (async (): Promise<ProfileState> => {
    let next: ProfileState;
    try {
      const { data, response } = await api.GET("/api/v1/profile", { headers: authHeaders() });
      if (data) {
        const stored = readStoredProfile(data);
        next = stored ? { status: "ready", stored } : { status: "error", reason: "server" };
      } else next = response.status === 404 ? EMPTY : { status: "error", reason: "server" };
    } catch {
      next = { status: "error", reason: "server" };
    }
    // Only keep it if the same user is still signed in.
    if (sameUser(currentMode(), mode)) {
      accountState = next;
      notify();
    }
    return next;
  })().finally(() => {
    accountLoad = null;
  });
  return accountLoad;
}

onModeChange((next, previous) => {
  if (sameUser(next, previous)) return; // a refreshed token for the same user
  accountState = null;
  accountLoad = null;
  notify();
  if (next.kind === "account") void loadAccountProfile();
});

// ---- Either -------------------------------------------------------------------------

export function readProfile(): ProfileState | null {
  const { kind } = currentMode();
  return kind === "account" ? accountState : kind === "browser" ? readBrowserProfile() : null;
}

export type SaveResult = { ok: true; stored: StoredProfile } | { ok: false; error: ApiError | null };

/**
 * Saves the whole profile where it lives now: this browser, or the account. In the
 * account the server sets `updated_at`, and the stored copy is replaced only when it
 * answers. `error` is null for a browser refusal (private mode, full storage).
 */
export async function saveProfile(stored: StoredProfile): Promise<SaveResult> {
  const mode = currentMode();
  if (mode.kind === "browser") return writeBrowserProfile(stored) ? { ok: true, stored } : { ok: false, error: null };
  if (mode.kind === "pending") return { ok: false, error: null };
  try {
    const { data, error, response } = await api.PUT("/api/v1/profile", { body: stored, headers: authHeaders() });
    if (!data) return { ok: false, error: toApiError(error, response) };
    const saved = readStoredProfile(data);
    if (!saved) return { ok: false, error: null };
    if (sameUser(currentMode(), mode)) {
      accountState = { status: "ready", stored: saved };
      notify();
    }
    return { ok: true, stored: saved };
  } catch {
    return { ok: false, error: networkError() };
  }
}

/**
 * The browser's copy as the server would store it (POST /api/v1/profile/normalized), so it
 * can be compared with the account's copy like for like. Null if that call fails; the
 * caller then compares the copies as they are.
 */
export async function normalizeOnServer(stored: StoredProfile): Promise<StoredProfile | null> {
  if (currentMode().kind !== "account") return null;
  try {
    const { data } = await api.POST("/api/v1/profile/normalized", { body: stored, headers: authHeaders() });
    return data ? readStoredProfile(data) : null;
  } catch {
    return null;
  }
}

export type ClearResult =
  | { ok: true; where: "browser" }
  | { ok: true; where: "account"; report: DeletionReport }
  | { ok: false; where: "browser" | "account"; error?: ApiError };

/**
 * "Clear my data". Signed out: the profile and the saved / not-for-me marks in this
 * browser. Signed in: everything the account stores (DELETE /api/v1/me/data, which keeps
 * the login), and this browser's copies too.
 */
export async function clearMyData(): Promise<ClearResult> {
  const mode = currentMode();
  if (mode.kind === "browser") {
    const profileGone = removeBrowserProfile();
    const marksGone = clearBrowserFeedback();
    return profileGone && marksGone ? { ok: true, where: "browser" } : { ok: false, where: "browser" };
  }
  if (mode.kind === "pending") return { ok: false, where: "browser" };
  try {
    const { data, error, response } = await api.DELETE("/api/v1/me/data", { headers: authHeaders() });
    if (!data) return { ok: false, where: "account", error: toApiError(error, response) };
    removeBrowserProfile();
    clearBrowserFeedback();
    resetAccountFeedback();
    if (sameUser(currentMode(), mode)) {
      accountState = EMPTY;
      notify();
    }
    return { ok: true, where: "account", report: data };
  } catch {
    return { ok: false, where: "account", error: networkError() };
  }
}

/** "Delete my account": DELETE /api/v1/me, then this browser's copies. The caller signs out. */
export async function deleteAccount(): Promise<{ ok: true } | { ok: false; error: ApiError }> {
  if (currentMode().kind !== "account") return { ok: false, error: networkError() };
  try {
    const { error, response } = await api.DELETE("/api/v1/me", { headers: authHeaders() });
    if (!response.ok) return { ok: false, error: toApiError(error, response) };
  } catch {
    return { ok: false, error: networkError() };
  }
  removeBrowserProfile();
  clearBrowserFeedback();
  return { ok: true };
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    if (event.key === PROFILE_KEY || event.key === null) listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

/**
 * The profile where it lives now. `null` while rendering on the server and while the
 * account's copy loads, so nothing flashes before it is known.
 */
export function useStoredProfile(): ProfileState | null {
  return useSyncExternalStore<ProfileState | null>(subscribe, readProfile, () => null);
}

/** For tests: forget the account's cached profile. */
export function resetAccountProfile() {
  accountState = null;
  accountLoad = null;
}
