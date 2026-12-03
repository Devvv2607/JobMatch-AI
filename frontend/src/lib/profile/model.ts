/**
 * The candidate's profile: the form the screens edit (`ProfileDraft`), the stored record
 * (`StoredProfile`, the API's schema, kept in this browser when signed out and in the
 * account when signed in), the conversions between them, and the validation messages.
 */
import type { components } from "../api-types";
import { knownCurrency } from "../fx";
import { COUNTRY_CODES } from "../generated/taxonomy";
import { MAX_SKILLS, MAX_SKILL_LENGTH, collapse } from "../skills";
import type { DealbreakerRule, RuleKind, SearchProfile } from "../types";

type Schemas = components["schemas"];
export type Workplace = NonNullable<Schemas["Preferences"]["workplace"]>[number];
export type Seniority = NonNullable<Schemas["Preferences"]["seniority"]>[number];
export type EmploymentType = Schemas["EmploymentTypeRule"]["allowed"][number];
export type Backer = Schemas["StartupBacked"]["backers"][number];
export type FieldId = Schemas["FieldChoice"]["id"];
type RuleOf<K extends RuleKind> = Extract<DealbreakerRule, { kind: K }>;

/**
 * The stored profile: exactly the API's `StoredProfile` (GET/PUT /api/v1/profile), so the
 * browser copy and the account copy are the same document. Version 2 has a real `field`
 * and a `min_salary` rule in the user's own currency.
 */
export type StoredProfile = {
  version: 2;
  profile: SearchProfile;
  rules: DealbreakerRule[];
  updated_at: string;
};

/** The 5a browser record (version 1): the field went in `query`, and the minimum salary was
 * a `min_salary_usd` rule plus what was typed. Read once and migrated (`migrateV1`). */
export type StoredProfileV1 = {
  version: 1;
  profile: Omit<SearchProfile, "field">;
  rules: DealbreakerRule[];
  query: string | null;
  min_salary_input?: { currency: "INR" | "USD"; amount: number } | null;
  updated_at: string;
};

/** The fields the form offers (the eval taxonomy), in this order, then "Other". */
export const FIELD_LABELS: Record<FieldId, string> = {
  ml_ai: "Machine learning and AI",
  data: "Data (engineering, science, analytics)",
  backend: "Backend engineering",
  full_stack: "Full-stack engineering",
  product_analyst: "Product analytics",
  other: "Other",
};
export const FIELD_IDS = Object.keys(FIELD_LABELS) as FieldId[];

/** The minimum salary the form takes: lakhs a year for INR, US dollars a year for USD. */
export type SalaryCurrency = "INR" | "USD";
export const LAKH = 100_000;

export const WORKPLACES: readonly Workplace[] = ["remote", "hybrid", "onsite"];
/** The levels onboarding offers; the API accepts more (lead, staff…) for the dealbreaker. */
export const LEVELS: readonly Seniority[] = ["intern", "junior", "mid", "senior"];
export const ALL_LEVELS: readonly Seniority[] = [
  "intern",
  "junior",
  "mid",
  "senior",
  "lead",
  "staff",
  "principal",
  "manager",
  "director",
  "executive",
];
export const EMPLOYMENT_TYPES: readonly EmploymentType[] = ["full_time", "part_time", "contract", "internship"];
export const BACKERS: readonly Backer[] = ["yc", "vc"];

/** The dealbreakers the form edits (every API kind but the legacy `min_salary_usd`). */
export type DraftKind = keyof RuleDrafts;

/** The order the dealbreakers appear in, on both screens. */
export const RULE_KINDS: readonly DraftKind[] = [
  "work_eligibility",
  "location",
  "workplace",
  "min_salary",
  "seniority",
  "employment_type",
  "posted_within_days",
  "exclude_industries",
  "exclude_companies",
  "exclude_staffing_agencies",
  "exclude_freelance_gigs",
  "startup_backed",
];

export const LIMITS = {
  skills: MAX_SKILLS,
  skillLength: MAX_SKILL_LENGTH,
  years: 60,
  fieldOther: 100,
  countries: 20,
  industries: 50,
  companies: 200,
  companyLength: 100,
  places: 20,
  placeLength: 100,
  days: 365,
  salary: 10_000_000,
  /** About the same ceiling as `salary` in US dollars (₹10 crore a year). */
  salaryLakhs: 1_000,
} as const;

/** Every dealbreaker has a draft, on or off, so turning one off keeps what was entered. */
export type RuleDrafts = {
  work_eligibility: { on: boolean; strict: boolean; country: string };
  /** Cities, states or countries, as a posting would write them. */
  location: { on: boolean; strict: boolean; places: string[] };
  workplace: { on: boolean; strict: boolean; allowed: Workplace[] };
  /**
   * `amount` is in LPA for INR and US dollars a year for USD, as typed. A rule stored in
   * another currency or per month (only possible through the API) is kept as `other` and
   * shown as is until the user changes it.
   */
  min_salary: {
    on: boolean;
    strict: boolean;
    amount: string;
    currency: SalaryCurrency;
    other?: Extract<DealbreakerRule, { kind: "min_salary" }> | null;
  };
  seniority: { on: boolean; strict: boolean; allowed: Seniority[] };
  employment_type: { on: boolean; strict: boolean; allowed: EmploymentType[] };
  exclude_industries: { on: boolean; strict: boolean; industries: string[] };
  exclude_companies: { on: boolean; strict: boolean; companies: string[] };
  startup_backed: { on: boolean; strict: boolean; backers: Backer[] };
  posted_within_days: { on: boolean; strict: boolean; days: string };
  exclude_staffing_agencies: { on: boolean; strict: boolean };
  exclude_freelance_gigs: { on: boolean; strict: boolean };
};

export type ProfileDraft = {
  skills: string[];
  levels: Seniority[];
  /** Kept as typed, so "2.5" and "" survive until validation. */
  years: string;
  /** "" until a field is picked; `fieldOther` is the text for "Other". */
  field: FieldId | "";
  fieldOther: string;
  countries: string[];
  workplace: Workplace[];
  rules: RuleDrafts;
};

export function emptyRules(): RuleDrafts {
  return {
    work_eligibility: { on: false, strict: false, country: "" },
    location: { on: false, strict: false, places: [] },
    workplace: { on: false, strict: false, allowed: [] },
    min_salary: { on: false, strict: false, amount: "", currency: "USD" },
    seniority: { on: false, strict: false, allowed: [] },
    employment_type: { on: false, strict: false, allowed: [] },
    exclude_industries: { on: false, strict: false, industries: [] },
    exclude_companies: { on: false, strict: false, companies: [] },
    startup_backed: { on: false, strict: false, backers: ["yc", "vc"] },
    posted_within_days: { on: false, strict: false, days: "30" },
    exclude_staffing_agencies: { on: false, strict: false },
    exclude_freelance_gigs: { on: false, strict: false },
  };
}

export function emptyDraft(): ProfileDraft {
  return {
    skills: [],
    levels: [],
    years: "",
    field: "",
    fieldOther: "",
    countries: [],
    workplace: [],
    rules: emptyRules(),
  };
}

function inOrder<T>(values: readonly T[], order: readonly T[]): T[] {
  return order.filter((v) => values.includes(v));
}

export function draftFromStored(stored: StoredProfile | null): ProfileDraft {
  const draft = emptyDraft();
  if (!stored) return draft;
  const { profile, rules } = stored;
  draft.skills = [...(profile.skills ?? [])];
  draft.levels = [...(profile.preferences?.seniority ?? [])];
  draft.years = profile.years_experience == null ? "" : String(profile.years_experience);
  draft.field = profile.field?.id ?? "";
  draft.fieldOther = profile.field?.other ?? "";
  draft.countries = [...(profile.preferences?.countries ?? [])];
  draft.workplace = [...(profile.preferences?.workplace ?? [])];
  const r = draft.rules;
  for (const rule of rules) {
    switch (rule.kind) {
      case "work_eligibility":
        r.work_eligibility = { on: true, strict: rule.strict, country: rule.country };
        break;
      case "location":
        r.location = { on: true, strict: rule.strict, places: [...rule.places] };
        break;
      case "exclude_staffing_agencies":
      case "exclude_freelance_gigs":
        r[rule.kind] = { on: true, strict: rule.strict };
        break;
      case "workplace":
        r.workplace = { on: true, strict: rule.strict, allowed: [...rule.allowed] };
        break;
      case "min_salary":
        r.min_salary = salaryDraftFromRule(rule);
        break;
      case "min_salary_usd":
        r.min_salary = { on: true, strict: rule.strict, amount: String(rule.amount), currency: "USD" };
        break;
      case "seniority":
        r.seniority = { on: true, strict: rule.strict, allowed: [...rule.allowed] };
        break;
      case "employment_type":
        r.employment_type = { on: true, strict: rule.strict, allowed: [...rule.allowed] };
        break;
      case "exclude_industries":
        r.exclude_industries = { on: true, strict: rule.strict, industries: [...rule.industries] };
        break;
      case "exclude_companies":
        r.exclude_companies = { on: true, strict: rule.strict, companies: [...rule.companies] };
        break;
      case "startup_backed":
        r.startup_backed = { on: true, strict: rule.strict, backers: [...rule.backers] };
        break;
      case "posted_within_days":
        r.posted_within_days = { on: true, strict: rule.strict, days: String(rule.days) };
        break;
    }
  }
  return draft;
}

/** The API rule for one draft, or null when it is off. Call only on a validated draft. */
function ruleFromDraft(kind: DraftKind, rules: RuleDrafts): DealbreakerRule | null {
  if (!rules[kind].on) return null;
  // Strict only means something where a posting can leave the answer out.
  const strict = STRICT_APPLIES.has(kind) && rules[kind].strict;
  switch (kind) {
    case "work_eligibility":
      return { kind, strict, country: rules.work_eligibility.country } satisfies RuleOf<typeof kind>;
    case "location":
      return { kind, strict, places: [...rules.location.places] } satisfies RuleOf<typeof kind>;
    case "exclude_staffing_agencies":
    case "exclude_freelance_gigs":
      return { kind, strict } satisfies RuleOf<typeof kind>;
    case "workplace":
      return { kind, strict, allowed: inOrder(rules.workplace.allowed, WORKPLACES) } satisfies RuleOf<typeof kind>;
    case "min_salary":
      return salaryRule(rules.min_salary, strict);
    case "seniority":
      return { kind, strict, allowed: inOrder(rules.seniority.allowed, ALL_LEVELS) } satisfies RuleOf<typeof kind>;
    case "employment_type":
      return {
        kind,
        strict,
        allowed: inOrder(rules.employment_type.allowed, EMPLOYMENT_TYPES),
      } satisfies RuleOf<typeof kind>;
    case "exclude_industries":
      return { kind, strict, industries: [...rules.exclude_industries.industries] } satisfies RuleOf<typeof kind>;
    case "exclude_companies":
      return { kind, strict, companies: [...rules.exclude_companies.companies] } satisfies RuleOf<typeof kind>;
    case "startup_backed":
      return { kind, strict, backers: inOrder(rules.startup_backed.backers, BACKERS) } satisfies RuleOf<typeof kind>;
    case "posted_within_days":
      return { kind, strict, days: Number(rules.posted_within_days.days) } satisfies RuleOf<typeof kind>;
  }
}

/** Call only on a draft that `validateDraft` passes. */
export function storedFromDraft(draft: ProfileDraft, now: Date = new Date()): StoredProfile {
  const years = draft.years.trim();
  const other = collapse(draft.fieldOther);
  return {
    version: 2,
    profile: {
      field: draft.field === "" ? null : { id: draft.field, other: draft.field === "other" ? other : null },
      skills: [...draft.skills],
      years_experience: years === "" ? null : Number(years),
      preferences: {
        workplace: inOrder(draft.workplace, WORKPLACES),
        countries: [...draft.countries],
        seniority: inOrder(draft.levels, ALL_LEVELS),
      },
    },
    rules: RULE_KINDS.map((kind) => ruleFromDraft(kind, draft.rules)).filter((r): r is DealbreakerRule => r !== null),
    updated_at: now.toISOString(),
  };
}

// ---- Minimum salary -------------------------------------------------------------------

type SalaryRule = Extract<DealbreakerRule, { kind: "min_salary" }>;

function salaryDraftFromRule(rule: SalaryRule): RuleDrafts["min_salary"] {
  const interval = rule.interval ?? "year";
  if (rule.currency === "INR" && interval === "year")
    return {
      on: true,
      strict: rule.strict ?? false,
      amount: String(Math.round((rule.amount / LAKH) * 100) / 100),
      currency: "INR",
    };
  if (rule.currency === "USD" && interval === "year")
    return { on: true, strict: rule.strict ?? false, amount: String(rule.amount), currency: "USD" };
  return { on: true, strict: rule.strict ?? false, amount: "", currency: "USD", other: rule };
}

/** The API rule for a validated salary draft: rupees or dollars a year, as typed. */
function salaryRule(draft: RuleDrafts["min_salary"], strict: boolean): SalaryRule {
  if (draft.other && draft.amount.trim() === "") return { ...draft.other, strict };
  const amount = salaryAmount(draft)!;
  return draft.currency === "INR"
    ? { kind: "min_salary", strict, amount: Math.round(amount * LAKH), currency: "INR", interval: "year" }
    : { kind: "min_salary", strict, amount, currency: "USD", interval: "year" };
}

// ---- Validation ---------------------------------------------------------------------

/** Field id -> a message that says what to do. Ids name the control the message belongs to. */
export type Errors = Partial<Record<string, string>>;

export type Section = "skills" | "level" | "where" | "dealbreakers";

/** A stored salary rule whose currency has left the backend's rate table (GET /api/v1/fx). */
export const RETIRED_CURRENCY = "This currency is no longer supported, please re-enter your minimum salary.";

export const SECTION_FIELDS: Record<Section, readonly string[]> = {
  skills: ["skills"],
  level: ["levels", "years", "field", "field_other"],
  where: ["countries", "preferred_workplace"],
  dealbreakers: RULE_KINDS,
};

const COUNTRIES = new Set(COUNTRY_CODES);

/** `required`: the step's minimum answer is asked for (Next and Save); Skip never asks. */
export function validateSection(section: Section, draft: ProfileDraft, required = true): Errors {
  const errors: Errors = {};
  switch (section) {
    case "skills":
      if (required && draft.skills.length === 0) errors.skills = "Add at least one skill so we can find matches.";
      else if (draft.skills.length > LIMITS.skills)
        errors.skills = `That’s more than ${LIMITS.skills} skills. Remove a few you use least.`;
      break;

    case "level": {
      if (required && draft.levels.length === 0) errors.levels = "Pick at least one level you’d take.";
      const years = draft.years.trim();
      if (years !== "") {
        const n = Number(years);
        if (!/^\d+(\.\d+)?$/.test(years) || Number.isNaN(n))
          errors.years = "Enter your years of experience as a number, like 3 or 1.5.";
        else if (n > LIMITS.years) errors.years = `Enter a number from 0 to ${LIMITS.years}.`;
      }
      const other = collapse(draft.fieldOther);
      if (draft.field === "other" && !other) errors.field_other = "Describe your field in a few words, like “Robotics”.";
      else if (draft.field === "other" && other.length > LIMITS.fieldOther)
        errors.field_other = `Keep your field under ${LIMITS.fieldOther} characters.`;
      break;
    }

    case "where":
      if (draft.countries.length > LIMITS.countries)
        errors.countries = `Pick up to ${LIMITS.countries} countries.`;
      else if (draft.countries.some((c) => !COUNTRIES.has(c)))
        errors.countries = "One of these countries isn’t one we know yet. Remove it and pick from the list.";
      break;

    case "dealbreakers":
      Object.assign(errors, validateRules(draft.rules));
      break;
  }
  return errors;
}

/**
 * The typed minimum as a number: whole dollars for USD (commas allowed as thousands
 * separators), lakhs with up to two decimals for INR. A comma in an INR amount is refused,
 * because "12,5" could mean 12.5 or 125.
 */
export function salaryAmount(rule: RuleDrafts["min_salary"]): number | null {
  if (rule.currency === "INR" && rule.amount.includes(",")) return null;
  const v = rule.amount.trim().replace(/,/g, "");
  const pattern = rule.currency === "INR" ? /^\d+(\.\d{1,2})?$/ : /^\d+$/;
  return pattern.test(v) ? Number(v) : null;
}

/** The typed minimum in whole US dollars a year, with `usdPerInr` from GET /api/v1/fx. */
export function salaryUsd(rule: RuleDrafts["min_salary"], usdPerInr: number): number | null {
  const amount = salaryAmount(rule);
  if (amount === null) return null;
  return rule.currency === "USD" ? Math.round(amount) : Math.round(amount * LAKH * usdPerInr);
}

/** INR when the first country is India, otherwise USD. */
export function defaultSalaryCurrency(countries: readonly string[]): SalaryCurrency {
  return countries[0] === "IN" ? "INR" : "USD";
}

function wholeNumber(value: string): number | null {
  const v = value.trim().replace(/,/g, "");
  return /^\d+$/.test(v) ? Number(v) : null;
}

function validateRules(r: RuleDrafts): Errors {
  const e: Errors = {};
  if (r.work_eligibility.on && !COUNTRIES.has(r.work_eligibility.country))
    e.work_eligibility = "Pick the country you can work from, or turn this off.";
  if (r.location.on) {
    if (r.location.places.length === 0) e.location = "Add at least one city, state or country, or turn this off.";
    else if (r.location.places.length > LIMITS.places) e.location = `Add up to ${LIMITS.places} places.`;
  }
  if (r.workplace.on && r.workplace.allowed.length === 0)
    e.workplace = "Pick at least one kind of workplace, or turn this off.";
  const kept = r.min_salary.other && r.min_salary.amount.trim() === "" ? r.min_salary.other : null;
  if (r.min_salary.on && kept && knownCurrency(kept.currency) === false)
    e.min_salary = RETIRED_CURRENCY;
  else if (r.min_salary.on && !kept) {
    const inr = r.min_salary.currency === "INR";
    const amount = salaryAmount(r.min_salary);
    if (amount === null || amount <= 0)
      e.min_salary = inr
        ? "Enter a yearly amount in lakhs, like 8 or 12.5."
        : "Enter a yearly amount in US dollars, like 30000.";
    else if (amount > (inr ? LIMITS.salaryLakhs : LIMITS.salary))
      e.min_salary = inr
        ? "That amount looks too high. Enter it in lakhs a year, like 12 for ₹12 LPA."
        : "That amount looks too high. Enter a yearly amount in US dollars.";
  }
  if (r.seniority.on && r.seniority.allowed.length === 0)
    e.seniority = "Pick at least one level, or turn this off.";
  if (r.employment_type.on && r.employment_type.allowed.length === 0)
    e.employment_type = "Pick at least one kind of employment, or turn this off.";
  if (r.posted_within_days.on) {
    const n = wholeNumber(r.posted_within_days.days);
    if (n === null || n < 1 || n > LIMITS.days) e.posted_within_days = `Enter a number of days from 1 to ${LIMITS.days}.`;
  }
  if (r.exclude_industries.on && r.exclude_industries.industries.length === 0)
    e.exclude_industries = "Pick at least one industry to avoid, or turn this off.";
  if (r.exclude_companies.on) {
    if (r.exclude_companies.companies.length === 0) e.exclude_companies = "Add at least one company, or turn this off.";
    else if (r.exclude_companies.companies.length > LIMITS.companies)
      e.exclude_companies = `Add up to ${LIMITS.companies} companies.`;
  }
  if (r.startup_backed.on && r.startup_backed.backers.length === 0)
    e.startup_backed = "Pick Y Combinator, a VC firm or both, or turn this off.";
  return e;
}

export function validateDraft(draft: ProfileDraft, required = false): Errors {
  return Object.assign(
    {},
    ...(Object.keys(SECTION_FIELDS) as Section[]).map((s) => validateSection(s, draft, required)),
  ) as Errors;
}

export function hasErrors(errors: Errors): boolean {
  return Object.values(errors).some(Boolean);
}

// ---- Words --------------------------------------------------------------------------

/**
 * One line per dealbreaker on what "strict" does. Level, employment type, company,
 * staffing agencies and gig work have no "unknown" outcome in rules.py (every job gets a
 * value), so strict would change nothing there: they get no switch, and are always
 * stored with `strict: false`.
 */
export const STRICT_TEXT: Partial<Record<RuleKind, string>> = {
  work_eligibility: "Strict also hides jobs that don’t say where they can be done from.",
  location: "Strict also hides jobs that don’t give a location.",
  workplace: "Strict also hides jobs that don’t say whether they’re remote, hybrid or on-site.",
  min_salary: "Strict also hides jobs that don’t list a salary.",
  min_salary_usd: "Strict also hides jobs that don’t list a salary.",
  posted_within_days: "Strict also hides jobs without a posting date.",
  exclude_industries: "Strict also hides jobs at companies whose industry we don’t know.",
  startup_backed: "Strict shows only companies we know are backed. Off, the rest stay in your list, marked.",
};

export const STRICT_APPLIES: ReadonlySet<RuleKind> = new Set(Object.keys(STRICT_TEXT) as RuleKind[]);

export const RULE_TITLES: Record<RuleKind, string> = {
  work_eligibility: "Where I can legally work",
  location: "Places",
  workplace: "Workplace",
  min_salary: "Minimum salary",
  min_salary_usd: "Minimum salary",
  seniority: "Level",
  employment_type: "Employment type",
  posted_within_days: "Posting age",
  exclude_industries: "Industries to avoid",
  exclude_companies: "Companies to avoid",
  startup_backed: "Startup-backed companies only",
  exclude_staffing_agencies: "No staffing agencies",
  exclude_freelance_gigs: "No freelance or gig work",
};

const INDUSTRY_WORDS: Record<string, string> = {
  ai: "AI",
  saas: "SaaS",
  "voice-ai": "Voice AI",
  "hr-tech": "HR tech",
  adtech: "Adtech",
  edtech: "Edtech",
  fintech: "Fintech",
  "e-commerce": "E-commerce",
};

export function industryLabel(tag: string): string {
  return INDUSTRY_WORDS[tag] ?? tag.replace(/-/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export const BACKER_LABELS: Record<Backer, string> = { yc: "Y Combinator", vc: "A VC firm" };

// ---- Reading back what was stored ---------------------------------------------------

const isObject = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

function strings(v: unknown, min: number, max: number, allowed?: readonly string[], maxLength = Infinity): boolean {
  return (
    Array.isArray(v) &&
    v.length >= min &&
    v.length <= max &&
    v.every((x) => typeof x === "string" && x.length > 0 && x.length <= maxLength && (!allowed || allowed.includes(x)))
  );
}

const wholeIn = (v: unknown, lo: number, hi: number) => typeof v === "number" && Number.isInteger(v) && v >= lo && v <= hi;

function isRule(r: unknown): boolean {
  if (!isObject(r) || typeof r.strict !== "boolean") return false;
  switch (r.kind) {
    case "work_eligibility":
      return typeof r.country === "string" && COUNTRIES.has(r.country);
    case "location":
      return strings(r.places, 1, LIMITS.places, undefined, LIMITS.placeLength);
    case "workplace":
      return strings(r.allowed, 1, WORKPLACES.length, WORKPLACES);
    case "min_salary_usd":
      return wholeIn(r.amount, 1, LIMITS.salary);
    case "min_salary":
      return (
        typeof r.amount === "number" &&
        r.amount > 0 &&
        r.amount <= 1e12 &&
        typeof r.currency === "string" &&
        /^[A-Z]{3}$/.test(r.currency) &&
        (r.interval === undefined || r.interval === "year" || r.interval === "month")
      );
    case "seniority":
      return strings(r.allowed, 1, ALL_LEVELS.length, ALL_LEVELS);
    case "employment_type":
      return strings(r.allowed, 1, EMPLOYMENT_TYPES.length, EMPLOYMENT_TYPES);
    case "posted_within_days":
      return wholeIn(r.days, 1, LIMITS.days);
    case "exclude_industries":
      return strings(r.industries, 1, LIMITS.industries);
    case "exclude_companies":
      return strings(r.companies, 1, LIMITS.companies);
    case "startup_backed":
      return strings(r.backers, 1, BACKERS.length, BACKERS);
    case "exclude_staffing_agencies":
    case "exclude_freelance_gigs":
      return true;
    default:
      return false; // An unknown kind fails closed.
  }
}

function isSearchProfile(profile: unknown): boolean {
  if (!isObject(profile)) return false;
  if (profile.skills !== undefined && !strings(profile.skills, 0, LIMITS.skills, undefined, LIMITS.skillLength))
    return false;
  const years = profile.years_experience;
  if (years != null && !(typeof years === "number" && Number.isFinite(years) && years >= 0 && years <= LIMITS.years))
    return false;
  const field = profile.field;
  if (field != null) {
    if (!isObject(field) || !FIELD_IDS.includes(field.id as FieldId)) return false;
    const other = field.other;
    if (field.id === "other" ? !(typeof other === "string" && other.trim() && other.length <= LIMITS.fieldOther) : other != null)
      return false;
  }
  const prefs = profile.preferences;
  if (prefs !== undefined) {
    if (!isObject(prefs)) return false;
    if (prefs.workplace !== undefined && !strings(prefs.workplace, 0, WORKPLACES.length, WORKPLACES)) return false;
    if (prefs.countries !== undefined && !strings(prefs.countries, 0, LIMITS.countries, COUNTRY_CODES)) return false;
    if (prefs.seniority !== undefined && !strings(prefs.seniority, 0, ALL_LEVELS.length, ALL_LEVELS)) return false;
  }
  return true;
}

/**
 * Whether a parsed record is a `StoredProfile` (version 2) all the way down, within the
 * API's limits. Anything else counts as damaged, so no screen ever works from a half-valid
 * record.
 */
export function isStoredProfile(value: unknown): value is StoredProfile {
  if (!isObject(value) || value.version !== 2) return false;
  const { profile, rules, updated_at } = value;
  if (!isSearchProfile(profile)) return false;
  if (!Array.isArray(rules) || rules.length > 20 || !rules.every(isRule)) return false;
  return typeof updated_at === "string" && !Number.isNaN(Date.parse(updated_at));
}

function isStoredProfileV1(value: unknown): value is StoredProfileV1 {
  if (!isObject(value) || value.version !== 1) return false;
  const { profile, rules, query, updated_at, min_salary_input } = value;
  if (!isObject(profile) || profile.field !== undefined || !isSearchProfile(profile)) return false;
  if (!Array.isArray(rules) || !rules.every(isRule)) return false;
  if (!(query === null || (typeof query === "string" && query.length <= 300))) return false;
  if (typeof updated_at !== "string" || Number.isNaN(Date.parse(updated_at))) return false;
  if (min_salary_input != null) {
    if (!isObject(min_salary_input)) return false;
    const { currency, amount } = min_salary_input;
    if (!(currency === "INR" || currency === "USD") || !(typeof amount === "number" && amount > 0)) return false;
  }
  return true;
}

/** "Data engineering" -> the `data` field when it names one, else "Other" with the text. */
export function fieldFromText(text: string | null): SearchProfile["field"] {
  const value = collapse(text ?? "").slice(0, LIMITS.fieldOther);
  if (!value) return null;
  const lower = value.toLowerCase();
  const known: [FieldId, RegExp][] = [
    ["ml_ai", /^(ml|ai|machine learning|machine learning and ai|ml\/ai|ai\/ml|ml engineering|ai engineering)$/],
    ["data", /^(data|data engineering|data science|data analytics|data \(engineering, science, analytics\))$/],
    ["backend", /^(backend|back-end|back end|backend engineering)$/],
    ["full_stack", /^(full stack|full-stack|fullstack|full-stack engineering|full stack engineering)$/],
    ["product_analyst", /^(product analyst|product analytics)$/],
  ];
  const hit = known.find(([, pattern]) => pattern.test(lower));
  return hit ? { id: hit[0], other: null } : { id: "other", other: value };
}

/**
 * A 5a browser record as version 2: `query` becomes the field (a known field by name, else
 * "Other" with the text), and the minimum salary becomes a `min_salary` rule in the
 * currency that was typed (LPA or US dollars a year).
 */
export function migrateV1(v1: StoredProfileV1): StoredProfile {
  const rules: DealbreakerRule[] = v1.rules.map((rule) => {
    if (rule.kind !== "min_salary_usd") return rule;
    const typed = v1.min_salary_input;
    if (typed?.currency === "INR")
      return { kind: "min_salary", strict: rule.strict, amount: Math.round(typed.amount * LAKH), currency: "INR", interval: "year" };
    return { kind: "min_salary", strict: rule.strict, amount: typed?.amount ?? rule.amount, currency: "USD", interval: "year" };
  });
  return {
    version: 2,
    profile: { ...v1.profile, field: fieldFromText(v1.query) },
    rules,
    updated_at: v1.updated_at,
  };
}

/** A stored record of either version, as version 2; null when it isn't one. */
export function readStoredProfile(value: unknown): StoredProfile | null {
  if (isStoredProfile(value)) return value;
  if (isStoredProfileV1(value)) return migrateV1(value);
  return null;
}

/** Search needs a field or skills (or a query), so a profile with neither is not enough. */
export function canSearch(stored: StoredProfile): boolean {
  const field = stored.profile.field;
  return (stored.profile.skills?.length ?? 0) > 0 || (!!field && (field.id !== "other" || !!field.other?.trim()));
}

/**
 * A canonical string of what a person would call "the profile" (not when it was saved),
 * with the API's defaults filled in, so a browser copy and the account's copy of the same
 * answers compare equal. Text is compared without case or extra spaces, and lists without
 * order ("Python, SQL" equals "sql,  python"). Used by the sign-in migration.
 */
export function profileFingerprint(stored: StoredProfile): string {
  const { profile, rules } = stored;
  const prefs = profile.preferences ?? {};
  return stableJson(
    canon({
      field: profile.field ? { id: profile.field.id, other: profile.field.other ?? null } : null,
      skills: profile.skills ?? [],
      years: profile.years_experience ?? null,
      workplace: prefs.workplace ?? [],
      countries: prefs.countries ?? [],
      seniority: prefs.seniority ?? [],
      rules: rules.map((rule) => ({
        ...rule,
        strict: rule.strict ?? false,
        ...(rule.kind === "min_salary" ? { interval: rule.interval ?? "year" } : {}),
        ...(rule.kind === "startup_backed" ? { backers: rule.backers ?? ["yc", "vc"] } : {}),
      })),
    }),
  );
}

/** Lower-case, single-spaced text; lists as sorted sets; objects key by key. */
function canon(value: unknown): unknown {
  if (typeof value === "string") return value.replace(/\s+/g, " ").trim().toLowerCase();
  if (Array.isArray(value)) {
    const items = value.map(canon);
    return [...new Map(items.map((item) => [stableJson(item), item])).entries()]
      .sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0))
      .map(([, item]) => item);
  }
  if (isObject(value)) return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, canon(v)]));
  return value;
}

function stableJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(stableJson).join(",")}]`;
  if (isObject(value))
    return `{${Object.keys(value)
      .sort()
      .filter((k) => value[k] !== undefined)
      .map((k) => `${JSON.stringify(k)}:${stableJson(value[k])}`)
      .join(",")}}`;
  return JSON.stringify(value);
}
