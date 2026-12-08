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
/** The API takes at most this many marks per request (FeedbackImport). */
export const IMPORT_CHUNK = 500;

export async function migrateBrowserFeedback(): Promise<boolean> {
  const mode = currentMode();
  if (mode.kind !== "account") return false;
  const raw = readBrowserFeedback();
  const items = Object.values(raw)
    .map(validFeedback)
    .filter((m): m is JobFeedback => m !== null);
  let latest: JobFeedback[] | null = null;
  for (let i = 0; i < items.length; i += IMPORT_CHUNK) {
    try {
      const { data } = await api.POST("/api/v1/feedback", {
        body: { items: items.slice(i, i + IMPORT_CHUNK) },
        headers: authHeaders(),
      });
      if (!data) return false;
      latest = data as JobFeedback[];
    } catch {
      return false;
    }
  }
  // Signed out meanwhile: the browser copy is in use again, so leave it as it is.
  if (!sameUser(currentMode(), mode)) return false;
  // Remove only what was there when the upload started (and the unreadable records).
  const now = { ...readBrowserFeedback() };
  for (const [key, mark] of Object.entries(raw)) if (now[key] === mark) delete now[key];
  if (Object.keys(now).length === 0) clearBrowserFeedback();
  else writeBrowser(now);
  // The server answers with the user's whole list after each import.
  if (latest) {
    accountMarks = Object.fromEntries(latest.map((m) => [m.job_id, m]));
    notify();
  }
  return true;
}

function forgetAccountState() {
  accountMarks = EMPTY;
  queues.clear();
  confirmed.clear();
  latestChange = new Map();
  failedJobs = new Set();
}

export function resetAccountFeedback() {
  forgetAccountState();
  notify();
}

onModeChange((next, previous) => {
  if (sameUser(next, previous)) return;
  forgetAccountState();
  notify();
});

/**
 * Per job: the requests are sent one after another (so a quick Save then Undo reaches the
 * server in that order), and the last change the server accepted, to fall back to.
 */
const queues = new Map<string, Promise<void>>();
const confirmed = new Map<string, JobFeedback | null>();
let latestChange = new Map<string, number>();
let changeCounter = 0;
/** Jobs whose last change the server refused: the card says so. */
let failedJobs: ReadonlySet<string> = new Set();

function setFailed(jobId: string, failed: boolean) {
  if (failedJobs.has(jobId) === failed) return;
  const next = new Set(failedJobs);
  if (failed) next.add(jobId);
  else next.delete(jobId);
  failedJobs = next;
  notify();
}

function sendAccount(jobId: string, mark: JobFeedback | null, before: JobFeedback | undefined) {
  const mode = currentMode();
  const change = ++changeCounter;
  latestChange.set(jobId, change);
  if (!confirmed.has(jobId)) confirmed.set(jobId, before ?? null);
  const run = async () => {
    let ok = false;
    try {
      const { response } = mark
        ? await api.POST("/api/v1/feedback", { body: { items: [mark] }, headers: authHeaders() })
        : await api.DELETE("/api/v1/feedback/{job_id}", {
            params: { path: { job_id: jobId } },
            headers: authHeaders(),
          });
      ok = response.ok;
    } catch {
      ok = false;
    }
    if (!sameUser(currentMode(), mode)) return;
    if (ok) confirmed.set(jobId, mark);
    // Only the newest change decides what the card shows; an older failure that a later
    // change replaced is not put back over it.
    if (latestChange.get(jobId) !== change) return;
    setFailed(jobId, !ok);
    if (ok) return;
    const restored = { ...accountMarks };
    const fallback = confirmed.get(jobId) ?? null;
    if (fallback) restored[jobId] = fallback;
    else delete restored[jobId];
    accountMarks = restored;
    notify();
  };
  const queued = (queues.get(jobId) ?? Promise.resolve()).then(run);
  queues.set(jobId, queued);
  void queued.finally(() => {
    if (queues.get(jobId) === queued) queues.delete(jobId);
  });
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

const NONE: ReadonlySet<string> = new Set();
const readFailed = () => (currentMode().kind === "account" ? failedJobs : NONE);

function subscribeMode(listener: () => void): () => void {
  return onModeChange(() => listener());
}

const inAccount = () => currentMode().kind === "account";

export function useJobFeedback(jobId: string) {
  const all = useSyncExternalStore(subscribe, read, () => EMPTY);
  const current = all[jobId] ?? null;
  /** The account refused the last change: it was undone, and the card says so. */
  const failed = useSyncExternalStore(subscribe, readFailed, () => NONE).has(jobId);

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

  /** Where marks are kept: the account when signed in (since 5c-1), else this browser. */
  const stored = useSyncExternalStore(subscribeMode, inAccount, () => false) ? "account" : "browser";

  return { current, save, dismiss, clear, failed, stored } as const;
}
