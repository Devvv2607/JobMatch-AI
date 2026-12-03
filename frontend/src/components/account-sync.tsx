"use client";

import { useEffect, useState } from "react";

import { ConfirmDialog } from "@/components/form/controls";
import { setMode } from "@/lib/account/mode";
import { planMigration, recordDecision, type Plan } from "@/lib/account/migration";
import { useAuth } from "@/lib/auth";
import { loadAccountFeedback, migrateBrowserFeedback } from "@/lib/feedback";
import { country } from "@/lib/format";
import { FIELD_LABELS, type StoredProfile } from "@/lib/profile/model";
import {
  loadAccountProfile,
  normalizeOnServer,
  readBrowserProfile,
  removeBrowserProfile,
  saveProfile,
} from "@/lib/profile/store";

const SAVED_ON = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "long", year: "numeric" });

/** A few words per profile, so the two copies can be told apart. */
export function profileLines(stored: StoredProfile): string[] {
  const { profile, rules } = stored;
  const field = profile.field ? (profile.field.id === "other" ? profile.field.other : FIELD_LABELS[profile.field.id]) : null;
  const skills = profile.skills ?? [];
  const countries = profile.preferences?.countries ?? [];
  return [
    `Field: ${field ?? "not set"}`,
    skills.length
      ? `Skills: ${skills.slice(0, 5).join(", ")}${skills.length > 5 ? ` and ${skills.length - 5} more` : ""}`
      : "Skills: none",
    countries.length ? `Countries: ${countries.map(country).join(", ")}` : "Countries: not set",
    `${rules.length} ${rules.length === 1 ? "dealbreaker" : "dealbreakers"}`,
    `Saved ${SAVED_ON.format(new Date(stored.updated_at))}`,
  ];
}

function Lines({ label, stored }: { label: string; stored: StoredProfile }) {
  return (
    <section aria-label={label} className="mt-3 rounded-md border border-rule px-4 py-3">
      <h3 className="text-sm font-semibold text-ink">{label}</h3>
      <ul className="mt-1 text-sm">
        {profileLines(stored).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
    </section>
  );
}

/**
 * Keeps the stores in step with the session (lib/account/mode.ts) and, on sign-in, moves
 * this browser's saved jobs into the account and asks what to do with its profile. Mounted
 * once, in the app's providers.
 */
export function AccountSync() {
  const { state } = useAuth();
  // The question to ask, and for which user: a plan for someone who has since signed out
  // is never shown.
  const [pending, setPending] = useState<{ userId: string; plan: Plan } | null>(null);
  const [failed, setFailed] = useState(false);

  const signedInUser = state.status === "signed-in" ? state.user.id : null;
  const token = state.status === "signed-in" ? state.accessToken : null;

  useEffect(() => {
    if (state.status === "loading") setMode({ kind: "pending" });
    else if (state.status === "signed-out") setMode({ kind: "browser" });
    else if (signedInUser && token) setMode({ kind: "account", userId: signedInUser, accessToken: token });
  }, [state.status, signedInUser, token]);

  // Once per sign-in: the account's copies, the saved-jobs move, then the profile question.
  useEffect(() => {
    if (!signedInUser) return;
    let live = true;
    void (async () => {
      const [account] = await Promise.all([loadAccountProfile(), loadAccountFeedback()]);
      await migrateBrowserFeedback();
      if (!live) return;
      const browser = readBrowserProfile();
      if (account.status === "error" || browser.status !== "ready") return;
      const accountCopy = account.status === "ready" ? account.stored : null;
      const normalized = accountCopy ? await normalizeOnServer(browser.stored) : null;
      if (!live) return;
      const next = planMigration(signedInUser, browser.stored, accountCopy, normalized);
      if (next.kind === "same") {
        recordDecision(signedInUser, next.hash, "same");
        return;
      }
      setFailed(false);
      setPending({ userId: signedInUser, plan: next });
    })();
    return () => {
      live = false;
    };
  }, [signedInUser]);

  if (!pending || pending.userId !== signedInUser) return null;
  const { userId, plan } = pending;
  if (plan.kind !== "offer" && plan.kind !== "choose") return null;

  function decide(choice: "browser" | "account" | "not_now") {
    if (plan.kind !== "offer" && plan.kind !== "choose") return;
    recordDecision(userId, plan.hash, choice);
    setPending(null);
  }

  async function keepBrowserCopy() {
    if (plan.kind !== "offer" && plan.kind !== "choose") return;
    const result = await saveProfile(plan.browser);
    if (!result.ok) {
      setFailed(true); // the browser copy is kept
      return;
    }
    removeBrowserProfile();
    decide("browser");
  }

  const failure = failed && (
    <p role="alert" className="mt-3 text-danger">
      We couldn’t save it to your account. Nothing was changed, and this browser’s copy is kept. Try again.
    </p>
  );

  if (plan.kind === "offer")
    return (
      <ConfirmDialog
        title="Save your profile to your account?"
        confirmLabel="Save to my account"
        cancelLabel="Not now"
        onConfirm={() => void keepBrowserCopy()}
        onCancel={() => decide("not_now")}
      >
        <p>
          This browser has a profile, and your account doesn’t yet. Save it to your account to use it when you sign
          in anywhere. This browser’s copy is then removed.
        </p>
        <Lines label="This browser’s profile" stored={plan.browser} />
        {failure}
      </ConfirmDialog>
    );

  return (
    <ConfirmDialog
      title="Which profile do you want to keep?"
      confirmLabel="Use this browser’s profile"
      cancelLabel="Keep my account’s profile"
      onConfirm={() => void keepBrowserCopy()}
      onCancel={() => decide("account")}
    >
      <p>
        Your account and this browser have different profiles. Pick one; we don’t mix them. If you use this browser’s,
        it replaces your account’s and is removed from this browser.
      </p>
      <Lines label="Your account’s profile" stored={plan.account} />
      <Lines label="This browser’s profile" stored={plan.browser} />
      {failure}
    </ConfirmDialog>
  );
}
