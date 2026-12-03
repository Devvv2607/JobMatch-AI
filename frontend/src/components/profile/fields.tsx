"use client";

import { useId, useState } from "react";

import { CheckboxGroup, ChipInput, FieldError, Hint, Input, Select, Switch } from "@/components/form/controls";
import { country, label } from "@/lib/format";
import { rateDate, usdHint, useFxRates } from "@/lib/fx";
import { COUNTRY_CODES, INDUSTRIES } from "@/lib/generated/taxonomy";
import {
  ALL_LEVELS,
  BACKERS,
  BACKER_LABELS,
  EMPLOYMENT_TYPES,
  FIELD_IDS,
  FIELD_LABELS,
  LAKH,
  LEVELS,
  LIMITS,
  RULE_KINDS,
  RULE_TITLES,
  STRICT_APPLIES,
  STRICT_TEXT,
  defaultSalaryCurrency,
  salaryAmount,
  salaryUsd,
  WORKPLACES,
  industryLabel,
  type DraftKind,
  type Errors,
  type FieldId,
  type ProfileDraft,
  type RuleDrafts,
  type SalaryCurrency,
} from "@/lib/profile/model";
import { MAX_SKILL_LENGTH, canonicalSkill, collapse, suggestSkills } from "@/lib/skills";

/** The id of the control a field's error belongs to (used to move focus to it). */
export const fieldId = (name: string) => `pf-${name}`;

export type FieldsProps = {
  draft: ProfileDraft;
  update: (change: (draft: ProfileDraft) => ProfileDraft) => void;
  errors: Errors;
  /** Onboarding shows the four main dealbreakers; the profile shows the ones that are on. */
  variant?: "onboarding" | "profile";
  /** A dealbreaker to show even if it would sit under "More" (the ruled-out list's edit link). */
  reveal?: DraftKind;
};

// ---- Resume (a placeholder until 5c) ---------------------------------------------------

export const RESUME_MAX_BYTES = 5 * 1024 * 1024;
const RESUME_TYPES: Record<string, string> = {
  "application/pdf": "pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
};

export type ResumeFile = { name: string; size: number };

function megabytes(bytes: number): string {
  const mb = bytes / (1024 * 1024);
  return `${mb < 0.1 ? "under 0.1" : mb.toFixed(1)} MB`;
}

/** Checks a chosen file in the browser. Nothing is read or sent. */
export function checkResume(file: File): { ok: ResumeFile } | { error: string } {
  const extension = file.name.includes(".") ? file.name.split(".").pop()!.toLowerCase() : "";
  const typeOk = RESUME_TYPES[file.type] !== undefined || (file.type === "" && ["pdf", "docx"].includes(extension));
  if (!typeOk || !["pdf", "docx"].includes(extension)) {
    const what = extension ? `a .${extension} file` : "not a PDF or Word file";
    return { error: `That’s ${what}. Choose a PDF or a Word (.docx) file.` };
  }
  if (file.size === 0) return { error: "That file is empty. Choose another one." };
  if (file.size > RESUME_MAX_BYTES)
    return { error: `That file is ${megabytes(file.size)}. Choose one that’s 5 MB or smaller.` };
  return { ok: { name: file.name, size: file.size } };
}

export function ResumeField({ file, onChange }: { file: ResumeFile | null; onChange: (file: ResumeFile | null) => void }) {
  const [error, setError] = useState<string | null>(null);
  const id = fieldId("resume");
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={id} className="text-sm font-medium">
        Resume
      </label>
      <Hint id={`${id}-hint`}>PDF or Word (.docx), up to 5 MB. It stays on your device.</Hint>
      <input
        id={id}
        type="file"
        accept=".pdf,.docx,application/pdf,application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        aria-describedby={`${id}-hint${error ? ` ${id}-error` : ""}`}
        aria-invalid={error ? true : undefined}
        onChange={(event) => {
          const chosen = event.target.files?.[0];
          if (!chosen) return;
          const result = checkResume(chosen);
          if ("error" in result) {
            setError(result.error);
            onChange(null);
            event.target.value = "";
          } else {
            setError(null);
            onChange(result.ok);
          }
        }}
        className="mt-1 block w-full text-sm text-muted file:mr-4 file:h-11 file:cursor-pointer file:rounded-md file:border file:border-rule file:bg-surface file:px-4 file:text-sm file:font-medium file:text-ink hover:file:border-muted"
      />
      <FieldError id={`${id}-error`}>{error ?? undefined}</FieldError>
      {file && !error && (
        <p role="status" className="text-sm">
          {file.name} ({megabytes(file.size)}) looks fine. Nothing was uploaded.
        </p>
      )}
    </div>
  );
}

// ---- Skills ----------------------------------------------------------------------------

export function skillFromText(text: string): { value: string } | { error: string } {
  const value = canonicalSkill(text);
  if (!value) return { error: "Type a skill first." };
  if (value.length > MAX_SKILL_LENGTH) return { error: `Keep each skill under ${MAX_SKILL_LENGTH} characters.` };
  return { value };
}

export function SkillsFields({ draft, update, errors }: FieldsProps) {
  return (
    <ChipInput
      id={fieldId("skills")}
      label="Your skills"
      hint="Tools, languages and methods you’d be happy to be asked about. Press Enter or a comma after each."
      values={draft.skills}
      onChange={(skills) => update((d) => ({ ...d, skills }))}
      suggest={(q, chosen) => suggestSkills(q, chosen).map((s) => ({ value: s, label: s }))}
      fromText={skillFromText}
      error={errors.skills}
      max={LIMITS.skills}
      maxMessage={`You can add up to ${LIMITS.skills} skills.`}
      placeholder="Add a skill…"
      emptyText="No skills added yet."
    />
  );
}

// ---- Level and experience --------------------------------------------------------------

export function LevelFields({ draft, update, errors }: FieldsProps) {
  return (
    <div className="space-y-6">
      <CheckboxGroup
        id={fieldId("levels")}
        legend="Levels you’d take"
        hint="Pick more than one if you’re between levels."
        options={LEVELS}
        labelFor={label}
        values={draft.levels}
        onChange={(levels) => update((d) => ({ ...d, levels }))}
        error={errors.levels}
      />
      <Input
        id={fieldId("years")}
        label="Years of experience"
        hint="Paid work in your field, internships included. Leave it blank if you’re starting out."
        value={draft.years}
        onChange={(years) => update((d) => ({ ...d, years }))}
        inputMode="decimal"
        suffix="years"
        error={errors.years}
        className="max-w-56"
      />
      <Select
        id={fieldId("field")}
        label="Field"
        hint="The kind of work you want. We search with it."
        value={draft.field}
        onChange={(field) => update((d) => ({ ...d, field: field as FieldId | "" }))}
        options={FIELD_IDS.map((id) => ({ value: id, label: FIELD_LABELS[id] }))}
        placeholder="Choose a field"
        error={errors.field}
      />
      {draft.field === "other" && (
        <Input
          id={fieldId("field_other")}
          label="Your field"
          hint="In a few words, like “Robotics” or “Embedded systems”."
          value={draft.fieldOther}
          onChange={(fieldOther) => update((d) => ({ ...d, fieldOther }))}
          error={errors.field_other}
          placeholder="Robotics"
        />
      )}
    </div>
  );
}

// ---- Where and how ---------------------------------------------------------------------

const COUNTRY_OPTIONS = COUNTRY_CODES.map((code) => ({ value: code, label: country(code) })).sort((a, b) =>
  a.label.localeCompare(b.label),
);

function suggestCountries(query: string, chosen: string[]) {
  const q = collapse(query).toLowerCase();
  return COUNTRY_OPTIONS.filter(
    (o) => !chosen.includes(o.value) && (o.label.toLowerCase().startsWith(q) || o.value.toLowerCase() === q),
  ).slice(0, 8);
}

function countryFromText(text: string): { value: string } | { error: string } {
  const q = collapse(text).toLowerCase();
  const hit = COUNTRY_OPTIONS.find((o) => o.label.toLowerCase() === q || o.value.toLowerCase() === q);
  return hit ? { value: hit.value } : { error: `We don’t know “${collapse(text)}” as a country yet. Pick one from the list.` };
}

export function WhereFields({ draft, update, errors }: FieldsProps) {
  return (
    <div className="space-y-6">
      <ChipInput
        id={fieldId("countries")}
        label="Countries you’d work in"
        hint="Where you live, or would move to. Remote jobs open to these count too."
        values={draft.countries}
        onChange={(countries) =>
          update((d) => ({
            ...d,
            countries,
            // "Where I can legally work" follows the first country until the user picks a
            // different one there: it is updated only while it is empty or still equals
            // the previous first country.
            rules:
              d.rules.work_eligibility.country === "" || d.rules.work_eligibility.country === (d.countries[0] ?? "")
                ? { ...d.rules, work_eligibility: { ...d.rules.work_eligibility, country: countries[0] ?? "" } }
                : d.rules,
          }))
        }
        suggest={suggestCountries}
        fromText={countryFromText}
        labelFor={country}
        error={errors.countries}
        max={LIMITS.countries}
        maxMessage={`You can pick up to ${LIMITS.countries} countries.`}
        placeholder="Add a country…"
        emptyText="No countries added yet."
      />
      <CheckboxGroup
        // Not "workplace": that id and error key belong to the workplace dealbreaker.
        id={fieldId("preferred_workplace")}
        legend="Ways of working you’d like"
        hint="A preference: it moves matching jobs up. To hide the others, use the workplace dealbreaker."
        options={WORKPLACES}
        labelFor={label}
        values={draft.workplace}
        onChange={(workplace) => update((d) => ({ ...d, workplace }))}
        error={errors.preferred_workplace}
      />
    </div>
  );
}

// ---- Dealbreakers ----------------------------------------------------------------------

const RULE_HELP: Record<DraftKind, string> = {
  work_eligibility: "Hide jobs that can’t be done from this country.",
  location: "Hide jobs that aren’t in one of these places.",
  workplace: "Hide jobs that aren’t one of these.",
  min_salary: "Hide jobs that pay less, comparing the top of the posted range with your minimum.",
  seniority: "Hide jobs at other levels.",
  employment_type: "Hide other kinds of employment.",
  posted_within_days: "Hide postings older than this.",
  exclude_industries: "Hide jobs at companies in these industries.",
  exclude_companies: "Hide jobs at these companies.",
  startup_backed: "Show only companies backed by Y Combinator or a VC firm.",
  exclude_staffing_agencies: "Hide jobs posted by recruiters or staffing firms for a client.",
  exclude_freelance_gigs: "Hide per-task or per-hour gig work, such as AI training or rating.",
};

function placeFromText(text: string): { value: string } | { error: string } {
  const value = collapse(text);
  if (!value) return { error: "Type a place first." };
  if (value.length > LIMITS.placeLength) return { error: `Keep each place under ${LIMITS.placeLength} characters.` };
  return { value };
}

function companyFromText(text: string): { value: string } | { error: string } {
  const value = collapse(text);
  if (!value) return { error: "Type a company name first." };
  if (value.length > LIMITS.companyLength) return { error: `Keep each name under ${LIMITS.companyLength} characters.` };
  return { value };
}

/** What a rule starts with when it's turned on, taken from the answers so far. */
function seeded(kind: DraftKind, draft: ProfileDraft): Partial<RuleDrafts[DraftKind]> {
  const r = draft.rules;
  switch (kind) {
    case "work_eligibility":
      return r.work_eligibility.country ? {} : { country: draft.countries[0] ?? "" };
    case "workplace":
      return r.workplace.allowed.length ? {} : { allowed: [...draft.workplace] };
    case "seniority":
      return r.seniority.allowed.length ? {} : { allowed: [...draft.levels] };
    case "min_salary":
      return r.min_salary.amount.trim() || r.min_salary.other ? {} : { currency: defaultSalaryCurrency(draft.countries) };
    default:
      return {};
  }
}

const CURRENCY_OPTIONS: { value: SalaryCurrency; label: string }[] = [
  { value: "INR", label: "₹ lakhs a year (LPA)" },
  { value: "USD", label: "US dollars a year" },
];

function SalaryValue({
  rule,
  onChange,
  error,
}: {
  rule: RuleDrafts["min_salary"];
  onChange: (patch: Partial<RuleDrafts["min_salary"]>) => void;
  error?: string;
}) {
  const id = fieldId("min_salary");
  const rates = useFxRates();
  const usdPerInr = rates?.usd_per_unit.INR ?? null;
  const usd = usdPerInr === null ? null : salaryUsd(rule, usdPerInr);
  const inr = rule.currency === "INR";

  // Switching currency converts what was typed (once the rates have loaded), so nothing
  // has to be re-entered.
  function setCurrency(currency: SalaryCurrency) {
    if (currency === rule.currency) return;
    const amount = salaryAmount(rule);
    if (amount === null || usdPerInr === null) return onChange({ currency });
    const converted =
      currency === "USD" ? String(usd) : String(Math.round((amount / usdPerInr / LAKH) * 100) / 100);
    onChange({ currency, amount: converted });
  }

  const other = rule.other && rule.amount.trim() === "" ? rule.other : null;
  return (
    <div className="flex flex-col gap-4 sm:flex-row sm:items-start">
      <div className="sm:w-60">
        <Select
          id={fieldId("min_salary-currency")}
          label="Currency"
          value={rule.currency}
          onChange={(v) => setCurrency(v as SalaryCurrency)}
          options={CURRENCY_OPTIONS}
        />
      </div>
      <div className="flex min-w-0 flex-col gap-1.5">
        <Input
          id={id}
          label="At least"
          value={rule.amount}
          onChange={(amount) => onChange({ amount })}
          inputMode={inr ? "decimal" : "numeric"}
          placeholder={other ? `${other.currency} ${other.amount.toLocaleString("en-US")}` : inr ? "8" : "30000"}
          hint={
            other
              ? `Saved as ${other.currency} ${other.amount.toLocaleString("en-US")} a ${other.interval ?? "year"}. Type an amount to replace it.`
              : undefined
          }
          error={error}
          note={
            inr && rates
              ? usd !== null && usd > 0 && !error
                ? `${usdHint(usd)} · rate of ${rateDate(rates)}`
                : `Compared in US dollars at the rate of ${rateDate(rates)}`
              : undefined
          }
          className="max-w-64"
        />
      </div>
    </div>
  );
}

function RuleValue({ kind, draft, setRule, error }: RuleProps) {
  const id = fieldId(kind);
  const r = draft.rules;
  switch (kind) {
    case "work_eligibility":
      return (
        <Select
          id={id}
          label="Country"
          value={r.work_eligibility.country}
          onChange={(country) => setRule(kind, { country })}
          options={COUNTRY_OPTIONS}
          placeholder="Choose a country"
          error={error}
        />
      );
    case "location":
      return (
        <ChipInput
          id={id}
          label="Cities, states or countries"
          hint="As a posting would write them, like “Bengaluru” or “Karnataka”. A job in any of them is kept."
          values={r.location.places}
          onChange={(places) => setRule(kind, { places })}
          fromText={placeFromText}
          error={error}
          max={LIMITS.places}
          maxMessage={`You can add up to ${LIMITS.places} places.`}
          placeholder="Add a city…"
          emptyText="No places added yet."
        />
      );
    case "exclude_staffing_agencies":
    case "exclude_freelance_gigs":
      return null;
    case "workplace":
      return (
        <CheckboxGroup
          id={id}
          legend="Keep jobs that are"
          options={WORKPLACES}
          labelFor={label}
          values={r.workplace.allowed}
          onChange={(allowed) => setRule(kind, { allowed })}
          error={error}
        />
      );
    case "min_salary":
      return <SalaryValue rule={r.min_salary} onChange={(patch) => setRule(kind, patch)} error={error} />;
    case "seniority":
      return (
        <CheckboxGroup
          id={id}
          legend="Keep jobs at these levels"
          options={ALL_LEVELS}
          labelFor={label}
          values={r.seniority.allowed}
          onChange={(allowed) => setRule(kind, { allowed })}
          error={error}
          columns
        />
      );
    case "employment_type":
      return (
        <CheckboxGroup
          id={id}
          legend="Keep jobs that are"
          options={EMPLOYMENT_TYPES}
          labelFor={label}
          values={r.employment_type.allowed}
          onChange={(allowed) => setRule(kind, { allowed })}
          error={error}
        />
      );
    case "posted_within_days":
      return (
        <Input
          id={id}
          label="Posted in the last"
          value={r.posted_within_days.days}
          onChange={(days) => setRule(kind, { days })}
          inputMode="numeric"
          suffix="days"
          error={error}
          className="max-w-56"
        />
      );
    case "exclude_industries":
      return (
        <CheckboxGroup
          id={id}
          legend="Avoid"
          options={INDUSTRIES}
          labelFor={industryLabel}
          values={r.exclude_industries.industries}
          onChange={(industries) => setRule(kind, { industries })}
          error={error}
          columns
        />
      );
    case "exclude_companies":
      return (
        <ChipInput
          id={id}
          label="Companies"
          values={r.exclude_companies.companies}
          onChange={(companies) => setRule(kind, { companies })}
          fromText={companyFromText}
          error={error}
          max={LIMITS.companies}
          maxMessage={`You can add up to ${LIMITS.companies} companies.`}
          placeholder="Add a company…"
          emptyText="No companies added yet."
        />
      );
    case "startup_backed":
      return (
        <CheckboxGroup
          id={id}
          legend="Backed by"
          options={BACKERS}
          labelFor={(b) => BACKER_LABELS[b]}
          values={r.startup_backed.backers}
          onChange={(backers) => setRule(kind, { backers })}
          error={error}
        />
      );
  }
}

type RuleProps = {
  kind: DraftKind;
  draft: ProfileDraft;
  setRule: <K extends DraftKind>(kind: K, patch: Partial<RuleDrafts[K]>) => void;
  error?: string;
};

function RuleControl({ kind, draft, setRule, error }: RuleProps) {
  const rule = draft.rules[kind];
  return (
    <li className="border-t border-rule py-5">
      <div>
        <Switch
          id={fieldId(`${kind}-on`)}
          label={RULE_TITLES[kind]}
          description={RULE_HELP[kind]}
          checked={rule.on}
          onChange={(on) => setRule(kind, on ? { on, ...seeded(kind, draft) } : { on })}
        />
        {rule.on && (
          <div className="mt-4 space-y-4 sm:pl-[3.25rem]">
            <RuleValue kind={kind} draft={draft} setRule={setRule} error={error} />
            {STRICT_APPLIES.has(kind) && (
              <Switch
                id={fieldId(`${kind}-strict`)}
                size="sm"
                label="Strict"
                description={STRICT_TEXT[kind]}
                checked={rule.strict}
                onChange={(strict) => setRule(kind, { strict })}
              />
            )}
          </div>
        )}
      </div>
    </li>
  );
}

/** The four dealbreakers most people need, shown first in onboarding. */
export const PRIMARY_RULES: readonly DraftKind[] = ["work_eligibility", "location", "workplace", "min_salary"];

/**
 * Which dealbreakers sit above "More", and which below, for a draft as it was when the
 * list first rendered. Onboarding: the four main ones. Profile: the ones that are on
 * (or the four main ones if none is). Both lists keep RULE_KINDS order.
 */
export function dealbreakerOrder(
  draft: ProfileDraft,
  variant: "onboarding" | "profile" = "onboarding",
): { shown: DraftKind[]; more: DraftKind[] } {
  const on = RULE_KINDS.filter((k) => draft.rules[k].on);
  const top = variant === "profile" && on.length > 0 ? on : PRIMARY_RULES;
  return { shown: RULE_KINDS.filter((k) => top.includes(k)), more: RULE_KINDS.filter((k) => !top.includes(k)) };
}

export function DealbreakerFields({ draft, update, errors, variant = "onboarding", reveal }: FieldsProps) {
  const setRule = <K extends DraftKind>(kind: K, patch: Partial<RuleDrafts[K]>) =>
    update((d) => ({ ...d, rules: { ...d.rules, [kind]: { ...d.rules[kind], ...patch } } }));
  // Fixed when the list first renders, so a rule never jumps between the two lists while
  // it is being switched on or off.
  const [{ shown, more }] = useState(() => dealbreakerOrder(draft, variant));
  const [expanded, setExpanded] = useState(
    () => more.some((k) => draft.rules[k].on && variant === "onboarding") || (!!reveal && more.includes(reveal)),
  );
  // An error in a hidden rule opens the list (so the summary's links can reach it), and
  // it stays open while that error is fixed: closing it is the user's choice.
  const hiddenError = more.some((k) => errors[k]);
  const [prevHiddenError, setPrevHiddenError] = useState(hiddenError);
  if (hiddenError !== prevHiddenError) {
    setPrevHiddenError(hiddenError);
    if (hiddenError) setExpanded(true);
  }
  const moreId = useId();
  return (
    <div>
      <p className="max-w-prose text-[0.9375rem] leading-relaxed text-muted">
        A dealbreaker hides jobs that break it. When a posting doesn’t say, we keep the job and mark it “Couldn’t
        check”, unless you make the rule strict.
      </p>
      <ul className="mt-4 border-b border-rule">
        {shown.map((kind) => (
          <RuleControl key={kind} kind={kind} draft={draft} setRule={setRule} error={errors[kind]} />
        ))}
      </ul>
      {more.length > 0 && (
        <div className="mt-2">
          <button
            type="button"
            aria-expanded={expanded}
            aria-controls={moreId}
            onClick={() => setExpanded(!expanded)}
            className="inline-flex min-h-11 items-center gap-2 text-[0.9375rem] font-medium text-accent"
          >
            {/* The name stays the visible text (WCAG 2.5.3); aria-expanded carries the state,
                and the chevron shows it: ▸ closed, turned to ▾ when open. */}
            <span
              aria-hidden="true"
              data-testid="more-chevron"
              className={`inline-block w-3 motion-safe:transition-transform ${expanded ? "rotate-90" : ""}`}
            >
              ▸
            </span>
            More dealbreakers ({more.length})
          </button>
          <ul id={moreId} hidden={!expanded} className="border-b border-rule">
            {more.map((kind) => (
              <RuleControl key={kind} kind={kind} draft={draft} setRule={setRule} error={errors[kind]} />
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

const ERROR_LABELS: Record<string, string> = {
  skills: "Your skills",
  levels: "Levels you’d take",
  years: "Years of experience",
  field: "Field",
  field_other: "Your field",
  countries: "Countries you’d work in",
  preferred_workplace: "Ways of working you’d like",
  ...RULE_TITLES,
};

/** The error summary's lines, in the order the fields appear on the page. */
export function summaryItems(errors: Errors, order: readonly string[]) {
  return order
    .filter((name) => errors[name])
    .map((name) => ({ id: fieldId(name), label: ERROR_LABELS[name] ?? name, message: errors[name]! }));
}
