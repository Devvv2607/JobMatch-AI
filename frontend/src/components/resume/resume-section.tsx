"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { Switch } from "@/components/form/controls";
import { ResumeField, type ResumeFile } from "@/components/profile/fields";
import { ConsentChoice } from "@/components/resume/consent-choice";
import { useAuthOptional } from "@/lib/auth";
import {
  deleteOriginal,
  getOptions,
  getSettings,
  getSummary,
  putSettings,
  type ResumeSettings,
  type ResumeSummary,
} from "@/lib/resume";

const DATE = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric" });

const LINK =
  "inline-flex h-11 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-surface hover:bg-accent-hover";

/** Onboarding's first step: signed in, a link to the resume flow; signed out, the file
 * check in the browser only (reading a resume needs an account). */
export function ResumeStart({
  file,
  onChange,
}: {
  file: ResumeFile | null;
  onChange: (file: ResumeFile | null) => void;
}) {
  const auth = useAuthOptional();
  if (auth?.state.status === "signed-in") {
    return (
      <div className="space-y-3">
        <p className="text-[0.9375rem]">We’ll pick out your experience, skills and education, and you check each one.</p>
        <Link href="/resume" className={LINK}>
          Read my resume
        </Link>
      </div>
    );
  }
  return (
    <div className="space-y-3">
      <ResumeField file={file} onChange={onChange} />
      <p className="text-sm text-muted">
        <Link href="/login" className="text-accent underline">
          Sign in
        </Link>{" "}
        to have your resume read for you.
      </p>
    </div>
  );
}

/** The profile page's Resume section. */
export function ResumeSection() {
  const auth = useAuthOptional();
  const signedIn = auth?.state.status === "signed-in";
  const [summary, setSummary] = useState<ResumeSummary | null>(null);
  const [settings, setSettings] = useState<ResumeSettings | null>(null);
  const [localAvailable, setLocalAvailable] = useState(true);
  const [message, setMessage] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!signedIn) return;
    let live = true;
    void Promise.all([getSummary(), getSettings(), getOptions()]).then(([s, t, o]) => {
      if (!live) return;
      setLocalAvailable(o.ok ? o.data.local_available : false);
      if (s.ok) setSummary(s.data);
      if (t.ok) setSettings(t.data);
      if (!s.ok || !t.ok) setError("We couldn’t load your resume settings. Reload the page to try again.");
    });
    return () => {
      live = false;
    };
  }, [signedIn]);

  if (!signedIn) {
    return (
      <p className="text-[0.9375rem] text-muted">
        <Link href="/login" className="text-accent underline">
          Sign in
        </Link>{" "}
        to have your resume read for you. For now, add your basics in the sections below.
      </p>
    );
  }

  async function save(next: ResumeSettings, done: string) {
    const result = await putSettings(next);
    if (!result.ok) return setError(result.error.message);
    setSettings(result.data);
    setError(null);
    setMessage(done);
  }

  async function removeOriginal() {
    const result = await deleteOriginal();
    if (!result.ok) return setError(result.error.message);
    setSummary((s) => (s ? { ...s, has_original: false } : s));
    setMessage("The original file is deleted. What you confirmed stays in your profile.");
  }

  return (
    <div className="space-y-6">
      {summary?.confirmed_id ? (
        <p className="text-[0.9375rem]">
          Your profile was filled in from <span className="font-medium">{summary.confirmed_filename}</span>
          {summary.confirmed_at ? `, confirmed ${DATE.format(new Date(summary.confirmed_at))}` : ""}.{" "}
          {summary.has_original ? "We keep the original file, encrypted." : "The original file is deleted."}
        </p>
      ) : (
        summary && <p className="text-[0.9375rem] text-muted">No resume read yet.</p>
      )}
      {summary?.pending_id && (
        <p className="text-[0.9375rem]">
          A resume is waiting for you to check it.{" "}
          <Link href="/resume" className="text-accent underline">
            Continue
          </Link>
        </p>
      )}
      <div className="flex flex-wrap gap-3">
        <Link href="/resume" className={LINK}>
          {summary?.confirmed_id ? "Read a new resume" : "Read my resume"}
        </Link>
        {summary?.has_original && (
          <button
            type="button"
            onClick={() => void removeOriginal()}
            className="inline-flex h-11 items-center rounded-md border border-danger/60 bg-surface px-4 text-sm font-medium text-danger hover:border-danger"
          >
            Delete the original file
          </button>
        )}
      </div>
      {settings && (
        <>
          <Switch
            id="delete-original"
            label="Delete the original file once I confirm"
            description="What you confirm stays in your profile either way."
            checked={settings.delete_original_after_parse}
            onChange={(on) =>
              void save(
                { ...settings, delete_original_after_parse: on },
                on ? "Originals will be deleted once you confirm." : "Originals will be kept, encrypted.",
              )
            }
          />
          <ConsentChoice
            legend="How your resume is read"
            value={settings.parse_provider ?? null}
            localAvailable={localAvailable}
            onChange={(provider) =>
              void save(
                { ...settings, parse_provider: provider },
                provider === "groq" ? "Resumes will be read with Groq." : "Resumes will be read on this server only.",
              )
            }
          />
        </>
      )}
      {message && (
        <p role="status" className="text-sm text-accent">
          {message}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-danger">
          {error}
        </p>
      )}
    </div>
  );
}
