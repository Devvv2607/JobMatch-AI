"use client";

import { authHeaders } from "./account/mode";
import { API_URL, ApiError, api, networkError, toApiError } from "./api";
import type { components } from "./api-types";

export type ParseStatus = components["schemas"]["ParseStatusOut"];
export type ParseResult = components["schemas"]["ParseResult"];
export type ParseItem = components["schemas"]["Item"];
export type HiddenFinding = components["schemas"]["HiddenFinding"];
export type ResumeSettings = components["schemas"]["UserSettingsDoc"];
export type ResumeSummary = components["schemas"]["ResumeSummary"];
export type ParseOptions = components["schemas"]["ParseOptions"];
export type ConfirmRequest = components["schemas"]["ConfirmRequest"];
export type StoredProfileOut = components["schemas"]["StoredProfile"];
export type ParseProvider = "groq" | "local";

export const GROQ_PRIVACY_URL = "https://groq.com/privacy-policy/";

export type Result<T> = { ok: true; data: T } | { ok: false; error: ApiError };

async function call<T>(
  run: () => Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<Result<T>> {
  try {
    const { data, error, response } = await run();
    if (data !== undefined && response.ok) return { ok: true, data };
    if (response.ok) return { ok: true, data: undefined as T };
    return { ok: false, error: toApiError(error, response) };
  } catch {
    return { ok: false, error: networkError() };
  }
}

export function getSettings(): Promise<Result<ResumeSettings>> {
  return call(() => api.GET("/api/v1/me/settings", { headers: authHeaders() }));
}

export function putSettings(body: ResumeSettings): Promise<Result<ResumeSettings>> {
  return call(() => api.PUT("/api/v1/me/settings", { body, headers: authHeaders() }));
}

/** Shown instead of the local option while no local model runs (owner, 2026-12-05). */
export const LOCAL_UNAVAILABLE = "Not available on this setup yet.";

export function getOptions(): Promise<Result<ParseOptions>> {
  return call(() => api.GET("/api/v1/resumes/options", { headers: authHeaders() }));
}

export function getSummary(): Promise<Result<ResumeSummary>> {
  return call(() => api.GET("/api/v1/resumes", { headers: authHeaders() }));
}

export function getParse(resumeId: string): Promise<Result<ParseStatus>> {
  return call(() =>
    api.GET("/api/v1/resumes/{resume_id}/parse", {
      params: { path: { resume_id: resumeId } },
      headers: authHeaders(),
    }),
  );
}

export function continueParse(
  resumeId: string,
  choice: "continue" | "local" | "rules_only",
): Promise<Result<ParseStatus>> {
  return call(() =>
    api.POST("/api/v1/resumes/{resume_id}/continue", {
      params: { path: { resume_id: resumeId } },
      body: { choice },
      headers: authHeaders(),
    }),
  );
}

export function retryParse(resumeId: string, switchToGroq: boolean): Promise<Result<ParseStatus>> {
  return call(() =>
    api.POST("/api/v1/resumes/{resume_id}/retry", {
      params: { path: { resume_id: resumeId } },
      body: { switch_to_groq: switchToGroq },
      headers: authHeaders(),
    }),
  );
}

export function confirmParse(resumeId: string, body: ConfirmRequest): Promise<Result<StoredProfileOut>> {
  return call(() =>
    api.POST("/api/v1/resumes/{resume_id}/confirm", {
      params: { path: { resume_id: resumeId } },
      body,
      headers: authHeaders(),
    }),
  );
}

export function deleteOriginal(): Promise<Result<void>> {
  return call(() => api.DELETE("/api/v1/resumes/original", { headers: authHeaders() }));
}

export function discardPending(): Promise<Result<void>> {
  return call(() => api.DELETE("/api/v1/resumes/pending", { headers: authHeaders() }));
}

export type Uploaded = { resume_id: string; parse_id: string };

/** The file goes as the raw request body; the server checks its type from the bytes. */
export async function uploadResume(file: File): Promise<Result<Uploaded>> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}/api/v1/resumes`, {
      method: "POST",
      body: file,
      credentials: "include",
      headers: {
        ...authHeaders(),
        "Content-Type": "application/octet-stream",
        "X-Filename": encodeURIComponent(file.name),
      },
    });
  } catch {
    return { ok: false, error: networkError() };
  }
  let body: unknown = undefined;
  try {
    body = await response.json();
  } catch {
    // An empty or non-JSON body falls through to the generic error.
  }
  if (response.status === 202 && body) return { ok: true, data: body as Uploaded };
  return { ok: false, error: toApiError(body, response) };
}

export const STEP_TEXT: Record<string, string> = {
  text: "Reading the text…",
  details: "Picking out your experience and skills…",
};

export const NOTE_TEXT: Record<string, string> = {
  llm_skipped_by_choice: "Only our rules read this resume, as you chose. Check the fields below and add anything missing.",
  llm_unavailable:
    "The reading model wasn’t available, so only our rules read this resume. Check the fields below and add anything missing.",
  llm_invalid_output:
    "The reading model’s answer couldn’t be used, so only our rules’ fields are shown. Check them and add anything missing.",
};

/** Failures the user can try again without a new file. */
export const RETRYABLE = new Set(["timeout", "worker_restart", "internal"]);
