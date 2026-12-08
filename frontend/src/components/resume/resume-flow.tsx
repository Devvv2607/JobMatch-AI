"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";

import { Button } from "@/components/button";
import { checkResume } from "@/components/profile/fields";
import { ConsentChoice } from "@/components/resume/consent-choice";
import { ReviewScreen } from "@/components/resume/review-screen";
import { useAuthOptional } from "@/lib/auth";
import { loadAccountProfile } from "@/lib/profile/store";
import {
  LOCAL_UNAVAILABLE,
  RETRYABLE,
  STEP_TEXT,
  confirmParse,
  continueParse,
  discardPending,
  getOptions,
  getParse,
  getSettings,
  getSummary,
  putSettings,
  retryParse,
  uploadResume,
  type ConfirmRequest,
  type ParseProvider,
  type ParseStatus,
  type ResumeSettings,
} from "@/lib/resume";

export const POLL_MS = 1500;

type Stage =
  | { kind: "loading" }
  | { kind: "error"; message: string }
  | { kind: "choose" }
  | { kind: "parsing"; resumeId: string; status: ParseStatus | null };

/** The whole resume flow for a signed-in user (docs/briefs/phase-5c.md §1, §3, §4). */
export function ResumeFlow() {
  const auth = useAuthOptional();
  const status = auth?.state.status;
  if (status === "signed-in") return <SignedInFlow />;
  if (status === undefined || status === "loading")
    return (
      <p role="status" className="text-muted">
        Loading…
      </p>
    );
  return (
    <div className="max-w-prose space-y-3 text-[0.9375rem]">
      <p>Reading a resume needs an account: the file and what we find in it are stored in your account, encrypted.</p>
      <p>
        <Link href="/login" className="text-accent underline">
          Sign in
        </Link>{" "}
        or{" "}
        <Link href="/register" className="text-accent underline">
          create an account
        </Link>
        . You can also fill in your profile by hand.
      </p>
    </div>
  );
}

function SignedInFlow() {
  const router = useRouter();
  const [stage, setStage] = useState<Stage>({ kind: "loading" });
  const [settings, setSettings] = useState<ResumeSettings | null>(null);
  const [choice, setChoice] = useState<ParseProvider | null>(null);
  // Until the options load, the local option is offered as before.
  const [localAvailable, setLocalAvailable] = useState(true);
  const [file, setFile] = useState<File | null>(null);
  const [fileError, setFileError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    (async () => {
      const [s, summary, options] = await Promise.all([getSettings(), getSummary(), getOptions()]);
      if (!live) return;
      if (!s.ok) return setStage({ kind: "error", message: s.error.message });
      const local = options.ok ? options.data.local_available : false;
      setLocalAvailable(local);
      setSettings(s.data);
      // A saved "this server only" can't be used without a local model: ask again.
      const saved = s.data.parse_provider ?? null;
      setChoice(saved === "local" && !local ? null : saved);
      const pending = summary.ok ? summary.data.pending_id : null;
      setStage(pending ? { kind: "parsing", resumeId: pending, status: null } : { kind: "choose" });
    })();
    return () => {
      live = false;
    };
  }, []);

  // While a parse runs (queued, extracting, or not yet fetched), poll its state.
  const parsingId = stage.kind === "parsing" ? stage.resumeId : null;
  const running =
    stage.kind === "parsing" && (stage.status === null || ["queued", "extracting"].includes(stage.status.status));
  useEffect(() => {
    if (!parsingId || !running) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const loop = async () => {
      const result = await getParse(parsingId);
      if (!live) return;
      if (!result.ok) return setStage({ kind: "error", message: result.error.message });
      setStage({ kind: "parsing", resumeId: parsingId, status: result.data });
      if (["queued", "extracting"].includes(result.data.status)) timer = setTimeout(() => void loop(), POLL_MS);
    };
    void loop();
    return () => {
      live = false;
      clearTimeout(timer);
    };
  }, [parsingId, running]);

  async function upload(event: React.FormEvent) {
    event.preventDefault();
    if (!choice) return setFileError("Choose how your resume is read first.");
    if (!file) return setFileError("Choose a file first.");
    setBusy(true);
    setNotice(null);
    if (settings?.parse_provider !== choice) {
      const saved = await putSettings({ ...(settings ?? { delete_original_after_parse: false }), parse_provider: choice });
      if (!saved.ok) {
        setBusy(false);
        return setFileError(saved.error.message);
      }
      setSettings(saved.data);
    }
    const result = await uploadResume(file);
    setBusy(false);
    if (!result.ok) return setFileError(result.error.message);
    setFileError(null);
    setStage({ kind: "parsing", resumeId: result.data.resume_id, status: null });
  }

  async function act(run: () => Promise<{ ok: boolean; error?: { message: string } }>, resumeId: string) {
    setBusy(true);
    const result = await run();
    setBusy(false);
    if (!result.ok) return setNotice(result.error?.message ?? "Something went wrong. Try again.");
    setStage({ kind: "parsing", resumeId, status: null });
  }

  async function startOver() {
    setBusy(true);
    await discardPending();
    setBusy(false);
    setFile(null);
    setStage({ kind: "choose" });
  }

  async function confirm(resumeId: string, body: ConfirmRequest) {
    setBusy(true);
    const result = await confirmParse(resumeId, body);
    setBusy(false);
    if (!result.ok) return setNotice(result.error.message);
    await loadAccountProfile();
    router.push("/profile?resume=saved");
  }

  if (stage.kind === "loading")
    return (
      <p role="status" className="text-muted">
        Loading…
      </p>
    );
  if (stage.kind === "error")
    return (
      <p role="alert" className="text-danger">
        {stage.message}
      </p>
    );

  if (stage.kind === "choose") {
    return (
      <form noValidate onSubmit={upload} className="space-y-8">
        <ConsentChoice value={choice} onChange={setChoice} localAvailable={localAvailable} />
        <div className="flex flex-col gap-1.5">
          <label htmlFor="resume-file" className="text-[0.9375rem] font-medium">
            Your resume
          </label>
          <p id="resume-file-hint" className="text-sm text-muted">
            PDF or Word (.docx), up to 5 MB, in English. Unconfirmed results are deleted after 7 days.
          </p>
          <input
            id="resume-file"
            type="file"
            accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            aria-describedby={`resume-file-hint${fileError ? " resume-file-error" : ""}`}
            aria-invalid={fileError ? true : undefined}
            onChange={(event) => {
              const chosen = event.target.files?.[0] ?? null;
              if (!chosen) return;
              const check = checkResume(chosen);
              if ("error" in check) {
                setFileError(check.error);
                setFile(null);
                event.target.value = "";
              } else {
                setFileError(null);
                setFile(chosen);
              }
            }}
            className="mt-1 block w-full text-sm text-muted file:mr-4 file:h-11 file:cursor-pointer file:rounded-md file:border file:border-rule file:bg-surface file:px-4 file:text-sm file:font-medium file:text-ink"
          />
          {fileError && (
            <p id="resume-file-error" role="alert" className="text-sm text-danger">
              {fileError}
            </p>
          )}
        </div>
        <Button type="submit" disabled={busy || !choice}>
          {busy ? "Uploading…" : "Read my resume"}
        </Button>
        {!choice && <p className="text-sm text-muted">Choose how it’s read to continue.</p>}
      </form>
    );
  }

  const { resumeId, status } = stage;
  const notices = notice && (
    <p role="alert" className="mb-4 text-sm text-danger">
      {notice}
    </p>
  );
  if (status === null || status.status === "queued" || status.status === "extracting") {
    return (
      <div aria-busy="true">
        {notices}
        <p role="status" className="text-lg">
          {status?.status === "extracting"
            ? `Reading your resume… ${STEP_TEXT[status.step ?? ""] ?? ""}`
            : "Waiting to start…"}
        </p>
        <p className="mt-2 text-sm text-muted">
          {status?.provider === "local" ? "On this server this takes a minute or two." : "This takes a few seconds."}
        </p>
        {status !== null && (
          <Button variant="quiet" className="mt-4" disabled={busy} onClick={() => void startOver()}>
            Upload another file
          </Button>
        )}
      </div>
    );
  }

  if (status.status === "needs_choice") {
    return (
      <div className="max-w-prose space-y-4">
        {notices}
        <h2 className="font-serif text-2xl font-medium">We couldn’t find your name</h2>
        <p className="text-[0.9375rem]">
          We hide your name before your resume is read, but we couldn’t tell which words are your name. Your email,
          phone and links are still hidden. What would you like to do?
        </p>
        <div className="flex flex-wrap gap-3">
          <Button disabled={busy} onClick={() => void act(() => continueParse(resumeId, "continue"), resumeId)}>
            Read it anyway
          </Button>
          {localAvailable && (
            <Button
              variant="quiet"
              disabled={busy}
              onClick={() => void act(() => continueParse(resumeId, "local"), resumeId)}
            >
              Read it on this server only
            </Button>
          )}
          <Button
            variant="quiet"
            disabled={busy}
            onClick={() => void act(() => continueParse(resumeId, "rules_only"), resumeId)}
          >
            Use our rules only
          </Button>
        </div>
        {!localAvailable && (
          <p className="text-sm text-muted">Reading it on this server only: {LOCAL_UNAVAILABLE}</p>
        )}
      </div>
    );
  }

  if (status.status === "failed") {
    const retryable = RETRYABLE.has(status.reason ?? "");
    return (
      <div className="max-w-prose space-y-4">
        {notices}
        <p role="alert" className="text-[0.9375rem]">
          {status.reason === "timeout" ? "Reading your resume took too long." : status.message}
        </p>
        <div className="flex flex-wrap gap-3">
          {retryable && (
            <Button disabled={busy} onClick={() => void act(() => retryParse(resumeId, false), resumeId)}>
              Try again
            </Button>
          )}
          {status.reason === "timeout" && status.provider === "local" && (
            <Button
              variant="quiet"
              disabled={busy}
              onClick={() =>
                void act(async () => {
                  const result = await retryParse(resumeId, true);
                  if (result.ok) setSettings((s) => (s ? { ...s, parse_provider: "groq" } : s));
                  return result;
                }, resumeId)
              }
            >
              Switch to Groq (faster)
            </Button>
          )}
          <Button variant="quiet" disabled={busy} onClick={() => void startOver()}>
            Upload another file
          </Button>
        </div>
        {status.reason === "timeout" && status.provider === "local" && (
          <p className="text-sm text-muted">
            Switching changes your saved choice to Groq for future uploads too. You can change it on your profile.
          </p>
        )}
      </div>
    );
  }

  if (status.status === "reviewing" && status.result) {
    return (
      <div>
        {notices}
        {status.provider === "groq" && settings?.parse_provider === "groq" && status.llm_provider === "groq" && (
          <p className="mb-4 text-sm text-muted">Read with Groq, with your name and contact details hidden.</p>
        )}
        <ReviewScreen status={status} saving={busy} onConfirm={(body) => void confirm(resumeId, body)} />
        <p className="mt-6">
          <button type="button" className="text-sm underline" disabled={busy} onClick={() => void startOver()}>
            Discard this and upload another file
          </button>
        </p>
      </div>
    );
  }

  return (
    <p className="text-[0.9375rem]">
      This resume is saved.{" "}
      <Link href="/profile" className="text-accent underline">
        Go to your profile
      </Link>
    </p>
  );
}
