"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";

import { Button } from "@/components/button";
import { ConfirmDialog, ErrorSummary, focusField } from "@/components/form/controls";
import { SaveFailed } from "@/components/profile/save-failed";
import { ResumeSection } from "@/components/resume/resume-section";
import { SiteHeader } from "@/components/site-header";
import { useAuthOptional } from "@/lib/auth";
import { country, label } from "@/lib/format";
import { useFxRates } from "@/lib/fx";
import {
  BACKER_LABELS,
  FIELD_LABELS,
  LAKH,
  RETIRED_CURRENCY,
  RULE_KINDS,
  RULE_TITLES,
  SECTION_FIELDS,
  draftFromStored,
  hasErrors,
  industryLabel,
  storedFromDraft,
  validateSection,
  type DraftKind,
  type Errors,
  type ProfileDraft,
  type Section,
  type StoredProfile,
} from "@/lib/profile/model";
import {
  clearMyData,
  deleteAccount,
  saveProfile,
  useStoredProfile,
  type DeletionReport,
  type SaveResult,
} from "@/lib/profile/store";
import type { DealbreakerRule } from "@/lib/types";

import {
  DealbreakerFields,
  LevelFields,
  SkillsFields,
  WhereFields,
  dealbreakerOrder,
  fieldId,
  summaryItems,
  type FieldsProps,
} from "./fields";

const SECTIONS: { id: Section; title: string; Fields: (props: FieldsProps) => React.ReactNode }[] = [
  { id: "skills", title: "Skills", Fields: SkillsFields },
  { id: "level", title: "Level and experience", Fields: LevelFields },
  { id: "where", title: "Where and how you work", Fields: WhereFields },
  { id: "dealbreakers", title: "Dealbreakers", Fields: DealbreakerFields },
];

const SAVED_AT = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", hour: "2-digit", minute: "2-digit" });

/** On the profile page only skills are asked for; the rest can stay empty, as in onboarding. */
const REQUIRED: Record<Section, boolean> = { skills: true, level: false, where: false, dealbreakers: false };

/** `editRule`: open the dealbreakers with this rule focused (the ruled-out list's link). */
export function Profile({ editRule }: { editRule?: string } = {}) {
  const state = useStoredProfile();
  const auth = useAuthOptional();
  const router = useRouter();
  const signedIn = auth?.state.status === "signed-in";
  const [cleared, setCleared] = useState<string | null>(null);
  const [confirm, setConfirm] = useState<"clear" | "delete-account" | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onClear() {
    setConfirm(null);
    setBusy(true);
    const result = await clearMyData();
    setBusy(false);
    if (!result.ok) {
      setCleared(null);
      setFailure(
        result.where === "browser"
          ? "Your browser didn’t let us clear everything. Try again, or clear this site’s data in the browser settings."
          : `We couldn’t delete your data. ${result.error?.message ?? ""} Nothing was deleted; try again.`,
      );
      return;
    }
    setFailure(null);
    setCleared(result.where === "browser" ? "Your data was cleared from this browser." : removedText(result.report));
  }

  async function onDeleteAccount() {
    setConfirm(null);
    setBusy(true);
    const result = await deleteAccount();
    setBusy(false);
    if (!result.ok) {
      setFailure(`We couldn’t delete your account. ${result.error.message} Nothing was deleted; try again.`);
      return;
    }
    // The server has already ended every session; this clears the page's copy.
    await auth?.logout();
    router.replace("/login?deleted=1");
  }

  return (
    <div className="min-h-dvh">
      <SiteHeader current="profile" skipLabel="Skip to your profile" />
      <main id="main" className="mx-auto w-full max-w-3xl px-4 pt-10 pb-20 sm:px-6 sm:pt-14">
        <h1 className="font-serif text-4xl leading-tight font-medium tracking-tight sm:text-5xl">Your profile</h1>
        <p className="mt-3 max-w-prose text-muted">
          {signedIn
            ? "Saved to your account, so it’s there wherever you sign in."
            : "Kept in this browser. Sign in to keep it in your account instead."}
        </p>

        <div className="mt-8">
          {state === null && (
            <p role="status" className="text-muted">
              Loading your profile…
            </p>
          )}
          {state?.status === "empty" && <EmptyProfile cleared={cleared} />}
          {state?.status === "error" && <UnreadableProfile reason={state.reason} />}
          {state?.status === "ready" && <ProfileSections stored={state.stored} editRule={toRuleKind(editRule)} />}
        </div>

        {state !== null && (
          <section aria-labelledby="your-data" className="mt-16 border-t border-rule pt-6">
            <h2 id="your-data" className="font-serif text-2xl font-medium">
              Your data
            </h2>
            {signedIn ? (
              <div className="mt-2 max-w-prose space-y-2 text-[0.9375rem] leading-relaxed text-muted">
                <p>
                  Your profile, dealbreakers, the jobs you saved or hid, and your resume are stored in your account, encrypted. “Delete
                  my data” removes all of it and keeps your sign-in. “Delete my account” removes the account too.
                </p>
                <p>
                  Accounts with no sign-in for 12 months are deleted, with everything in them. We don’t send email, so
                  there is no warning first.
                </p>
              </div>
            ) : (
              <p className="mt-2 max-w-prose text-[0.9375rem] leading-relaxed text-muted">
                Your profile and the jobs you saved or hid are kept in this browser only. Clearing removes them from
                here; nothing is stored anywhere else.
              </p>
            )}
            {failure && (
              <p role="alert" className="mt-3 text-sm text-danger">
                {failure}
              </p>
            )}
            <div className="mt-4 flex flex-wrap gap-3">
              <button
                type="button"
                disabled={busy}
                onClick={() => setConfirm("clear")}
                className="inline-flex h-11 items-center rounded-md border border-danger/60 bg-surface px-4 text-sm font-medium text-danger hover:border-danger disabled:opacity-60"
              >
                {signedIn ? "Delete my data" : "Clear my data"}
              </button>
              {signedIn && (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => setConfirm("delete-account")}
                  className="inline-flex h-11 items-center rounded-md border border-danger/60 bg-surface px-4 text-sm font-medium text-danger hover:border-danger disabled:opacity-60"
                >
                  Delete my account
                </button>
              )}
            </div>
          </section>
        )}

        {confirm === "clear" && (
          <ConfirmDialog
            title={signedIn ? "Delete your data?" : "Clear your data?"}
            confirmLabel={signedIn ? "Delete my data" : "Clear my data"}
            cancelLabel="Keep my data"
            tone="danger"
            onConfirm={() => void onClear()}
            onCancel={() => setConfirm(null)}
          >
            <p>
              {signedIn
                ? "This deletes your profile, dealbreakers, saved and hidden jobs, and your resume and its file from your account and this browser. You stay signed in. It can’t be undone."
                : "This removes your profile and your saved and hidden jobs from this browser. It can’t be undone."}
            </p>
          </ConfirmDialog>
        )}
        {confirm === "delete-account" && auth?.state.status === "signed-in" && (
          <ConfirmDialog
            title="Delete your account?"
            confirmLabel="Delete my account for good"
            cancelLabel="Keep my account"
            tone="danger"
            onConfirm={() => void onDeleteAccount()}
            onCancel={() => setConfirm(null)}
          >
            <p>
              This deletes the account for {auth.state.user.email} and everything stored in it: your profile,
              dealbreakers, saved and hidden jobs, and your resume. You’ll be signed out everywhere. It can’t be undone.
            </p>
          </ConfirmDialog>
        )}
      </main>
    </div>
  );
}

/** "Deleted your profile, 3 saved or hidden jobs and 2 cached searches." */
export function removedText(report: DeletionReport): string {
  const parts: string[] = [];
  if (report.profile) parts.push("your profile and dealbreakers");
  if (report.feedback) parts.push(`${report.feedback} saved or hidden ${report.feedback === 1 ? "job" : "jobs"}`);
  if (report.resumes) {
    const one = report.resumes === 1;
    const files = report.resume_files ? (one ? " and its file" : " and their files") : "";
    parts.push(`${one ? "your resume" : `${report.resumes} resumes`}${files}`);
  }
  const other = report.tasks + report.other_rows + report.cached_items;
  if (other) parts.push(`${other} cached ${other === 1 ? "item" : "items"}`);
  if (parts.length === 0) return "There was nothing stored to delete. You’re still signed in.";
  const list = parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(", ")} and ${parts.at(-1)}`;
  return `Deleted ${list}. You’re still signed in.`;
}

function EmptyProfile({ cleared }: { cleared: string | null }) {
  return (
    <section className="border-y border-rule py-10">
      {cleared && (
        <p role="status" className="mb-4 text-sm font-medium text-accent">
          {cleared}
        </p>
      )}
      <h2 className="font-serif text-2xl font-medium">No profile yet</h2>
      <p className="mt-2 max-w-prose text-[0.9375rem] leading-relaxed text-muted">
        Add your skills, level and dealbreakers, and we’ll use them to pick today’s matches. It takes about two minutes.
      </p>
      <Link
        href="/onboarding"
        className="mt-5 inline-flex h-11 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-surface hover:bg-accent-hover"
      >
        Set up your profile
      </Link>
    </section>
  );
}

function UnreadableProfile({ reason }: { reason: "unreadable" | "damaged" | "server" }) {
  return (
    <section role="alert" className="rounded-md border border-danger/40 bg-danger-bg px-5 py-6">
      <h2 className="font-serif text-2xl font-medium">We couldn’t read your saved profile</h2>
      <p className="mt-2 max-w-prose text-[0.9375rem]">
        {reason === "unreadable"
          ? "Your browser is blocking storage for this site. Allow it, then reload this page."
          : reason === "server"
            ? "Your account’s profile didn’t load. Check your connection and reload this page."
            : "The copy in this browser is damaged. Set your profile up again, or clear your data below to start clean."}
      </p>
      {reason === "damaged" && (
        <Link
          href="/onboarding"
          className="mt-5 inline-flex h-11 items-center rounded-md border border-accent bg-accent px-4 text-sm font-medium text-surface hover:bg-accent-hover"
        >
          Set up your profile again
        </Link>
      )}
    </section>
  );
}

// ---- Sections --------------------------------------------------------------------------

function sectionSlice(section: Section, draft: ProfileDraft): unknown {
  switch (section) {
    case "skills":
      return draft.skills;
    case "level":
      return [draft.levels, draft.years, draft.field];
    case "where":
      return [draft.countries, draft.workplace];
    case "dealbreakers":
      return draft.rules;
  }
}

type Pending = { kind: "section"; section: Section } | { kind: "link"; href: string };

function toRuleKind(value: string | undefined): DraftKind | undefined {
  if (value === "min_salary_usd") return "min_salary"; // a ruled-out link from an older rule
  return (RULE_KINDS as readonly string[]).includes(value ?? "") ? (value as DraftKind) : undefined;
}

/** Where focus goes for one dealbreaker: its value control, or its switch if it is off or has none. */
function ruleFocusId(kind: DraftKind, draft: ProfileDraft): string {
  const hasValue = kind !== "exclude_staffing_agencies" && kind !== "exclude_freelance_gigs";
  return draft.rules[kind].on && hasValue ? fieldId(kind) : fieldId(`${kind}-on`);
}

/** Summary lines in page order: for dealbreakers, the order the list shows them in. */
function summaryOrder(section: Section, baseline: ProfileDraft): readonly string[] {
  if (section !== "dealbreakers") return SECTION_FIELDS[section];
  const { shown, more } = dealbreakerOrder(baseline, "profile");
  return [...shown, ...more];
}

function ProfileSections({ stored, editRule }: { stored: StoredProfile; editRule?: DraftKind }) {
  const router = useRouter();
  // Opened from a ruled-out job's "Edit this dealbreaker": start with that rule in edit mode.
  const [editing, setEditing] = useState<Section | null>(editRule ? "dealbreakers" : null);
  const [draft, setDraft] = useState<ProfileDraft>(() => draftFromStored(stored));
  const [errors, setErrors] = useState<Errors>({});
  const [summaryAttempt, setSummaryAttempt] = useState(0);
  // The ruled-out list's "Edit this dealbreaker" link, used once: after Save or Cancel the
  // URL loses ?edit, so a reload or Back doesn't reopen the editor.
  const [deepLink, setDeepLink] = useState<DraftKind | undefined>(editRule);
  const [saved, setSaved] = useState<Section | null>(null);
  const [saveFailed, setSaveFailed] = useState<SaveResult | null>(null);
  const [saving, setSaving] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const focusAfter = useRef<string | null>(editRule ? ruleFocusId(editRule, draftFromStored(stored)) : null);

  const baseline = draftFromStored(stored);
  const dirty =
    editing !== null && JSON.stringify(sectionSlice(editing, draft)) !== JSON.stringify(sectionSlice(editing, baseline));

  useEffect(() => {
    if (!focusAfter.current) return;
    focusField(focusAfter.current);
    focusAfter.current = null;
  });

  // Unsaved changes: warn on reload or closing the tab, and catch links on the page.
  useEffect(() => {
    if (!dirty) return;
    const onBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    const onClick = (event: MouseEvent) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey) return;
      const link = (event.target as Element | null)?.closest?.("a[href]");
      if (!link) return;
      const href = link.getAttribute("href")!;
      if (href.startsWith("#")) return;
      event.preventDefault();
      setPending({ kind: "link", href });
    };
    window.addEventListener("beforeunload", onBeforeUnload);
    document.addEventListener("click", onClick, true);
    return () => {
      window.removeEventListener("beforeunload", onBeforeUnload);
      document.removeEventListener("click", onClick, true);
    };
  }, [dirty]);

  function open(section: Section) {
    setDraft(draftFromStored(stored));
    setErrors({});
    setSummaryAttempt(0);
    setSaved(null);
    setSaveFailed(null);
    setEditing(section);
    focusAfter.current = fieldId(SECTION_FIELDS[section][0]!);
  }

  function requestEdit(section: Section) {
    if (dirty) setPending({ kind: "section", section });
    else open(section);
  }

  function close(section: Section) {
    setEditing(null);
    setErrors({});
    setSummaryAttempt(0);
    if (deepLink) {
      setDeepLink(undefined);
      router.replace("/profile");
    }
    focusAfter.current = `edit-${section}`;
  }

  function update(change: (d: ProfileDraft) => ProfileDraft) {
    const next = change(draft);
    setDraft(next);
    if (editing && hasErrors(errors)) {
      const now = validateSection(editing, next, REQUIRED[editing]);
      setErrors(Object.fromEntries(Object.keys(errors).flatMap((k) => (now[k] ? [[k, now[k]]] : []))) as Errors);
    }
  }

  async function save(event: React.FormEvent, section: Section) {
    event.preventDefault();
    const problems = validateSection(section, draft, REQUIRED[section]);
    const first = SECTION_FIELDS[section].find((name) => problems[name]);
    if (first) {
      // The summary at the top of the section takes focus; inline errors stay by each field.
      setErrors(problems);
      setSummaryAttempt((n) => n + 1);
      return;
    }
    // Only this section changes; the rest stays as stored.
    const merged: ProfileDraft = { ...baseline };
    if (section === "skills") merged.skills = draft.skills;
    if (section === "level")
      Object.assign(merged, { levels: draft.levels, years: draft.years, field: draft.field, fieldOther: draft.fieldOther });
    if (section === "where") Object.assign(merged, { countries: draft.countries, workplace: draft.workplace });
    if (section === "dealbreakers") merged.rules = draft.rules;
    setSaving(true);
    const result = await saveProfile(storedFromDraft(merged));
    setSaving(false);
    if (!result.ok) {
      setSaveFailed(result);
      return;
    }
    setSaved(section);
    close(section);
  }

  function discardAndContinue() {
    const next = pending;
    setPending(null);
    if (editing) close(editing);
    if (next?.kind === "section") open(next.section);
    if (next?.kind === "link") router.push(next.href);
  }

  const editingTitle = SECTIONS.find((s) => s.id === editing)?.title.toLowerCase();

  return (
    <div>
      <p className="text-sm text-muted">Last saved {SAVED_AT.format(new Date(stored.updated_at))}</p>

      <section aria-labelledby="resume-heading" className="mt-8 border-t border-rule py-8">
        <h2 id="resume-heading" className="font-serif text-2xl font-medium">
          Resume
        </h2>
        <div className="mt-4">
          <ResumeSection />
        </div>
      </section>

      {SECTIONS.map(({ id, title, Fields }) => {
        const headingId = `${id}-heading`;
        const isEditing = editing === id;
        return (
          <section key={id} aria-labelledby={headingId} className="border-t border-rule py-8">
            <div className="flex items-baseline justify-between gap-4">
              <h2 id={headingId} className="font-serif text-2xl font-medium">
                {title}
              </h2>
              {!isEditing && (
                <button
                  id={`edit-${id}`}
                  type="button"
                  onClick={() => requestEdit(id)}
                  className="inline-flex h-11 items-center text-sm text-accent underline decoration-rule underline-offset-4 hover:decoration-accent"
                >
                  Edit <span className="sr-only">{title.toLowerCase()}</span>
                </button>
              )}
            </div>
            {saved === id && !isEditing && (
              <p role="status" className="mt-1 text-sm font-medium text-accent">
                Saved.
              </p>
            )}

            {isEditing ? (
              <form noValidate onSubmit={(e) => void save(e, id)} aria-label={`Edit ${title.toLowerCase()}`} className="mt-4">
                {summaryAttempt > 0 && (
                  <ErrorSummary
                    className="mb-6"
                    level={3}
                    items={summaryItems(errors, summaryOrder(id, baseline))}
                    attempt={summaryAttempt}
                  />
                )}
                <Fields
                  draft={draft}
                  update={update}
                  errors={errors}
                  variant="profile"
                  reveal={id === "dealbreakers" ? deepLink : undefined}
                />
                {saveFailed && !saveFailed.ok && <SaveFailed error={saveFailed.error} className="mt-4" />}
                {/* Under 640 px the bar sticks to the bottom while the section is edited. */}
                <div
                  data-testid="edit-actions"
                  className="sticky bottom-0 z-10 -mx-4 mt-6 flex gap-3 border-t border-rule bg-paper px-4 py-3 sm:static sm:mx-0 sm:border-0 sm:bg-transparent sm:p-0"
                >
                  <Button type="submit" disabled={saving} className="flex-1 sm:flex-none">
                    {saving ? "Saving…" : "Save"}
                  </Button>
                  <Button type="button" variant="quiet" onClick={() => close(id)} className="flex-1 sm:flex-none">
                    Cancel
                  </Button>
                </div>
              </form>
            ) : (
              <Summary section={id} stored={stored} />
            )}
          </section>
        );
      })}

      {pending && (
        <ConfirmDialog
          title="Discard your changes?"
          confirmLabel="Discard changes"
          cancelLabel="Keep editing"
          onConfirm={discardAndContinue}
          onCancel={() => setPending(null)}
        >
          <p>You changed your {editingTitle} but haven’t saved.</p>
        </ConfirmDialog>
      )}
    </div>
  );
}

// ---- Read-only summaries ---------------------------------------------------------------

function Nothing({ children }: { children: string }) {
  return <span className="text-muted">{children}</span>;
}

function Facts({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="mt-4 grid grid-cols-1 gap-x-8 gap-y-1 text-[0.9375rem] sm:grid-cols-[12rem_1fr] sm:gap-y-3">
      {rows.map(([term, value]) => (
        <div key={term} className="contents">
          <dt className="text-muted">{term}</dt>
          <dd className="mb-3 sm:mb-0">{value}</dd>
        </div>
      ))}
    </dl>
  );
}

const list = (values: string[]) => values.join(", ");

export function ruleSummary(rule: DealbreakerRule): string {
  switch (rule.kind) {
    case "work_eligibility":
      return country(rule.country);
    case "location":
      return list(rule.places);
    case "exclude_staffing_agencies":
    case "exclude_freelance_gigs":
      return "On";
    case "workplace":
      return list(rule.allowed.map(label));
    case "min_salary_usd":
      return `At least $${rule.amount.toLocaleString("en-US")} a year`;
    case "min_salary": {
      const interval = rule.interval ?? "year";
      if (rule.currency === "INR" && interval === "year")
        return `At least ₹${Math.round((rule.amount / LAKH) * 100) / 100} LPA`;
      if (rule.currency === "USD") return `At least $${rule.amount.toLocaleString("en-US")} a ${interval}`;
      return `At least ${rule.currency} ${rule.amount.toLocaleString("en-US")} a ${interval}`;
    }
    case "seniority":
      return list(rule.allowed.map(label));
    case "employment_type":
      return list(rule.allowed.map(label));
    case "posted_within_days":
      return `Posted in the last ${rule.days} days`;
    case "exclude_industries":
      return list(rule.industries.map(industryLabel));
    case "exclude_companies":
      return list(rule.companies);
    case "startup_backed":
      return list(rule.backers.map((b) => BACKER_LABELS[b]));
  }
}

function Summary({ section, stored }: { section: Section; stored: StoredProfile }) {
  const rates = useFxRates();
  const { profile, rules } = stored;
  const field = profile.field;
  const prefs = profile.preferences ?? {};
  switch (section) {
    case "skills":
      return profile.skills?.length ? (
        <ul aria-label="Your skills" className="mt-4 flex flex-wrap gap-2">
          {profile.skills.map((s) => (
            <li key={s} className="rounded-sm border border-rule bg-surface px-2.5 py-1 text-[0.9375rem]">
              {s}
            </li>
          ))}
        </ul>
      ) : (
        <p className="mt-4 text-[0.9375rem] text-muted">No skills yet. Add a few so we can find matches.</p>
      );
    case "level":
      return (
        <Facts
          rows={[
            ["Levels you’d take", prefs.seniority?.length ? list(prefs.seniority.map(label)) : <Nothing>Not set</Nothing>],
            [
              "Experience",
              profile.years_experience == null ? (
                <Nothing>Not set</Nothing>
              ) : (
                `${profile.years_experience} ${profile.years_experience === 1 ? "year" : "years"}`
              ),
            ],
            [
              "Field",
              field ? (field.id === "other" ? field.other : FIELD_LABELS[field.id]) : <Nothing>Not set</Nothing>,
            ],
          ]}
        />
      );
    case "where":
      return (
        <Facts
          rows={[
            ["Countries", prefs.countries?.length ? list(prefs.countries.map(country)) : <Nothing>Not set</Nothing>],
            ["Ways of working", prefs.workplace?.length ? list(prefs.workplace.map(label)) : <Nothing>Not set</Nothing>],
          ]}
        />
      );
    case "dealbreakers":
      return rules.length ? (
        <Facts
          rows={rules.map((rule) => [
            RULE_TITLES[rule.kind],
            <>
              {ruleSummary(rule)}
              {rule.strict && <span className="ml-2 rounded-sm border border-rule px-1.5 py-0.5 text-xs">Strict</span>}
              {rule.kind === "min_salary" && rates && !(rule.currency in rates.usd_per_unit) && (
                <span className="mt-1 block text-sm text-danger">
                  {RETIRED_CURRENCY} Until then, this dealbreaker isn’t applied.
                </span>
              )}
            </>,
          ])}
        />
      ) : (
        <p className="mt-4 text-[0.9375rem] text-muted">None set. Every job that fits your skills can show up.</p>
      );
  }
}
