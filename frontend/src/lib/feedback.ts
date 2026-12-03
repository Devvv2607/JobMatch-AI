"use client";

import { useCallback, useSyncExternalStore } from "react";

import { authHeaders, currentMode, onModeChange, sameUser } from "./account/mode";
import { api } from "./api";
import { DISMISS_REASONS, type DismissReason, type JobFeedback } from "./types";

/**
 * Saved / Not for me. Signed out: kept in this browser (as in 5a). Signed in: stored in
 * the account (GET/POST/DELETE /api/v1/feedback), changed here first and put back if the
 * server refuses.
 */
export const FEEDBACK_KEY = "jobmatch.feedback.v1";

type FeedbackMap = Record<string, JobFeedback>;

const listeners = new Set<() => void>();
const EMPTY: FeedbackMap = {};

function notify() {
  listeners.forEach((listener) => listener());
}

// ---- This browser ---------------------------------------------------------------------

let browserCache: { raw: string | null; value: FeedbackMap } = { raw: null, value: {} };

const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

/** A browser record the API would accept, else null (it is then left out of an upload). */
export function validFeedback(value: unknown): JobFeedback | null {
  if (!isObject(value)) return null;
  const { job_id, action, reason, note, created_at } = value;
  if (typeof job_id !== "string" || !/^[0-9a-f-]{36}$/i.test(job_id)) return null;
  if (typeof created_at !== "string" || Number.isNaN(Date.parse(created_at))) return null;
  if (action === "saved") return { job_id, action, reason: null, note: null, created_at };
  if (action !== "dismissed" || !DISMISS_REASONS.includes(reason as DismissReason)) return null;
  const text = reason === "other" && typeof note === "string" ? note.trim().slice(0, 200) || null : null;
  return { job_id, action, reason: reason as DismissReason, note: text, created_at };
}

export function readBrowserFeedback(): FeedbackMap {
  if (typeof window === "undefined") return EMPTY;
  let raw: string | null = null;
  try {
    raw = window.localStorage.getItem(FEEDBACK_KEY);
  } catch {
    return browserCache.value;
  }
  if (raw === browserCache.raw) return browserCache.value;
  let value: FeedbackMap = {};
  try {
    const parsed: unknown = raw ? JSON.parse(raw) : {};
    if (isObject(parsed)) value = parsed as FeedbackMap;
  } catch {
    value = {};
  }
  browserCache = { raw, value };
  return value;
}

function writeBrowser(next: FeedbackMap) {
  try {
    window.localStorage.setItem(FEEDBACK_KEY, JSON.stringify(next));
  } catch {
    // Storage full or blocked: keep it in memory for this session.
    browserCache = { raw: browserCache.raw, value: next };
  }
  notify();
}

/** Forget every saved / not-for-me mark in this browser. False if storage refused. */
export function clearBrowserFeedback(): boolean {
  let ok = true;
  try {
    window.localStorage.removeItem(FEEDBACK_KEY);
  } catch {
    ok = false;
  }
  browserCache = { raw: null, value: {} };
  notify();
  return ok;
}

// ---- The account ----------------------------------------------------------------------

let accountMarks: FeedbackMap = EMPTY;

export async function loadAccountFeedback(): Promise<void> {
  const mode = currentMode();
  if (mode.kind !== "account") return;
  try {
    const { data } = await api.GET("/api/v1/feedback", { headers: authHeaders() });
    if (data && sameUser(currentMode(), mode)) {
      accountMarks = Object.fromEntries(data.map((m) => [m.job_id, m as JobFeedback]));
      notify();
    }
  } catch {
    // Marks are a convenience: without them every card shows unsaved.
  }
}

/**
 * Moves this browser's marks into the account (on sign-in). The server keeps the newest
 * mark per job. The browser copy is removed only after the server has them; marks the API
 * would refuse are dropped from the upload. True when there was nothing to move or it
 * worked.
 */
export async function migrateBrowserFeedback(): Promise<boolean> {
  const mode = currentMode();
  if (mode.kind !== "account") return false;
  const items = Object.values(readBrowserFeedback())
    .map(validFeedback)
    .filter((m): m is JobFeedback => m !== null);
  if (items.length === 0) {
    clearBrowserFeedback();
    return true;
  }
  try {
    const { data } = await api.POST("/api/v1/feedback", { body: { items }, headers: authHeaders() });
    if (!data) return false;
    clearBrowserFeedback();
    if (sameUser(currentMode(), mode)) {
      accountMarks = Object.fromEntries(data.map((m) => [m.job_id, m as JobFeedback]));
      notify();
    }
    return true;
  } catch {
    return false;
  }
}

export function resetAccountFeedback() {
  accountMarks = EMPTY;
  notify();
}

onModeChange((next, previous) => {
  if (sameUser(next, previous)) return;
  accountMarks = EMPTY;
  notify();
});

async function sendAccount(jobId: string, mark: JobFeedback | null, before: JobFeedback | undefined) {
  const mode = currentMode();
  try {
    const { response } = mark
      ? await api.POST("/api/v1/feedback", { body: { items: [mark] }, headers: authHeaders() })
      : await api.DELETE("/api/v1/feedback/{job_id}", {
          params: { path: { job_id: jobId } },
          headers: authHeaders(),
        });
    if (response.ok) return;
  } catch {
    // fall through: put the old mark back
  }
  if (!sameUser(currentMode(), mode)) return;
  const restored = { ...accountMarks };
  if (before) restored[jobId] = before;
  else delete restored[jobId];
  accountMarks = restored;
  notify();
}

// ---- Either ---------------------------------------------------------------------------

function read(): FeedbackMap {
  const { kind } = currentMode();
  return kind === "account" ? accountMarks : kind === "browser" ? readBrowserFeedback() : EMPTY;
}

function setMark(jobId: string, mark: JobFeedback | null) {
  if (currentMode().kind === "pending") return;
  if (currentMode().kind === "browser") {
    const next = { ...readBrowserFeedback() };
    if (mark) next[jobId] = mark;
    else delete next[jobId];
    writeBrowser(next);
    return;
  }
  const before = accountMarks[jobId];
  const next = { ...accountMarks };
  if (mark) next[jobId] = mark;
  else delete next[jobId];
  accountMarks = next;
  notify();
  void sendAccount(jobId, mark, before);
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  const onStorage = (event: StorageEvent) => {
    // key is null when another tab cleared all of localStorage.
    if (event.key === FEEDBACK_KEY || event.key === null) listener();
  };
  window.addEventListener("storage", onStorage);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", onStorage);
  };
}

export function useJobFeedback(jobId: string) {
  const all = useSyncExternalStore(subscribe, read, () => EMPTY);
  const current = all[jobId] ?? null;

  const save = useCallback(() => {
    setMark(jobId, { job_id: jobId, action: "saved", reason: null, note: null, created_at: new Date().toISOString() });
  }, [jobId]);

  const dismiss = useCallback(
    (reason: DismissReason, note: string | null) => {
      setMark(jobId, {
        job_id: jobId,
        action: "dismissed",
        reason,
        note: reason === "other" && note ? note.slice(0, 200) : null,
        created_at: new Date().toISOString(),
      });
    },
    [jobId],
  );

  const clear = useCallback(() => setMark(jobId, null), [jobId]);

  return { current, save, dismiss, clear };
}
