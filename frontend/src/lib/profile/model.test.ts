import { describe, expect, it, vi } from "vitest";

import { check, rulesItemSchema, schemaFor } from "@/test/schema";

import type { DealbreakerRule } from "../types";
import {
  LAKH,
  RULE_KINDS,
  STRICT_APPLIES,
  STRICT_TEXT,
  canSearch,
  defaultSalaryCurrency,
  draftFromStored,
  emptyDraft,
  fieldFromText,
  profileFingerprint,
  readStoredProfile,
  salaryUsd,
  storedFromDraft,
  validateDraft,
  validateSection,
  type DraftKind,
  type ProfileDraft,
  type StoredProfile,
} from "./model";
import { PROFILE_KEY, readBrowserProfile as readProfile, writeBrowserProfile as writeProfile } from "./store";

/** One rule of every kind, as the API takes them. */
function everyRule(strict: boolean): DealbreakerRule[] {
  return [
    { kind: "work_eligibility", country: "IN", strict },
    { kind: "location", places: ["Bengaluru", "Pune"], strict },
    { kind: "workplace", allowed: ["remote", "hybrid"], strict },
    { kind: "min_salary", amount: 20 * LAKH, currency: "INR", interval: "year", strict },
    { kind: "seniority", allowed: ["junior", "mid"], strict },
    { kind: "employment_type", allowed: ["full_time", "contract"], strict },
    { kind: "posted_within_days", days: 60, strict },
    { kind: "exclude_industries", industries: ["crypto", "adtech"], strict },
    { kind: "exclude_companies", companies: ["Vantage Dynamics", "Orbitpay"], strict },
    { kind: "exclude_staffing_agencies", strict },
    { kind: "exclude_freelance_gigs", strict },
    { kind: "startup_backed", backers: ["yc"], strict },
  ];
}

function filledDraft(): ProfileDraft {
  const draft = emptyDraft();
  draft.skills = ["Python", "PostgreSQL", "Some in-house tool"];
  draft.levels = ["mid", "junior"];
  draft.years = "2.5";
  draft.field = "data";
  draft.countries = ["IN", "DE"];
  draft.workplace = ["hybrid", "remote"];
  return draft;
}

const stored = (rules: DealbreakerRule[]): StoredProfile => ({
  version: 2,
  profile: {
    field: null,
    skills: ["Python"],
    years_experience: 3,
    preferences: { workplace: [], countries: [], seniority: [] },
  },
  rules,
  updated_at: "2026-11-28T10:00:00.000Z",
});

describe("every dealbreaker round-trips through storage with its strict flag", () => {
  it.each(RULE_KINDS.map((kind) => [kind]))("%s", (kind: DraftKind) => {
    for (const strict of [true, false]) {
      const rule = everyRule(strict).find((r) => r.kind === kind)!;
      // Strict is kept where it means something; elsewhere it is always stored off.
      const expected = { ...rule, strict: STRICT_APPLIES.has(kind) && strict };
      // Through the form and back...
      const draft = draftFromStored(stored([rule]));
      expect(draft.rules[kind]).toMatchObject({ on: true });
      const again = storedFromDraft(draft);
      expect(again.rules).toEqual([expected]);
      // ...and through localStorage, twice.
      expect(writeProfile(again)).toBe(true);
      const read = readProfile();
      expect(read.status).toBe("ready");
      expect(read.status === "ready" && read.stored.rules).toEqual([expected]);
      expect(read.status === "ready" && storedFromDraft(draftFromStored(read.stored)).rules).toEqual([expected]);
    }
  });

  it("all twelve together, in a fixed order, and a rule turned off keeps its values but isn't stored", () => {
    const draft = draftFromStored(stored(everyRule(true)));
    expect(storedFromDraft(draft).rules.map((r) => r.kind)).toEqual(RULE_KINDS);
    draft.rules.min_salary.on = false;
    const out = storedFromDraft(draft);
    expect(out.rules.map((r) => r.kind)).not.toContain("min_salary");
    expect(draft.rules.min_salary.amount).toBe("20");
  });
});

describe("stored data matches the API schema", () => {
  it("profile and rules fit SearchProfile and SearchRequest.rules, and the record fits StoredProfile", () => {
    const draft = filledDraft();
    draft.rules = draftFromStored(stored(everyRule(true))).rules;
    expect(validateDraft(draft, true)).toEqual({});
    const out = storedFromDraft(draft);

    expect(check(out.profile, schemaFor("SearchProfile"))).toEqual([]);
    for (const rule of out.rules) expect(check(rule, rulesItemSchema())).toEqual([]);
    // What PUT /api/v1/profile takes, and a whole search request built from it.
    expect(check(out, schemaFor("StoredProfile"))).toEqual([]);
    expect(check({ profile: out.profile, rules: out.rules, limit: 5 }, schemaFor("SearchRequest"))).toEqual([]);
    expect(out.profile).toEqual({
      field: { id: "data", other: null },
      skills: ["Python", "PostgreSQL", "Some in-house tool"],
      years_experience: 2.5,
      preferences: { workplace: ["remote", "hybrid"], countries: ["IN", "DE"], seniority: ["junior", "mid"] },
    });
  });

  it("a field of your own is kept as Other with the text, tidied", () => {
    const draft = filledDraft();
    draft.field = "other";
    draft.fieldOther = "  Robotics   software ";
    expect(validateDraft(draft, true)).toEqual({});
    const out = storedFromDraft(draft);
    expect(out.profile.field).toEqual({ id: "other", other: "Robotics software" });
    expect(check(out.profile, schemaFor("SearchProfile"))).toEqual([]);
    draft.fieldOther = "  ";
    expect(validateSection("level", draft).field_other).toMatch(/^Describe your field/);
  });

  // The schema allows it; the API's SearchRequest still needs skills or a query, which is
  // why the matches page treats it as no profile (canSearch, below).
  it("an empty profile (every step skipped) is a valid SearchProfile", () => {
    const out = storedFromDraft(emptyDraft());
    expect(check(out.profile, schemaFor("SearchProfile"))).toEqual([]);
    expect(out.rules).toEqual([]);
    expect(out.profile.field).toBeNull();
  });

  it("the checker does catch a bad value", () => {
    expect(check({ skills: "Python" }, schemaFor("SearchProfile"))).not.toEqual([]);
    expect(check({ kind: "posted_within_days", days: 400, strict: false }, rulesItemSchema())).not.toEqual([]);
    expect(check({ kind: "workplace", allowed: ["office"], strict: false }, rulesItemSchema())).not.toEqual([]);
  });
});

describe("validation messages", () => {
  it("say what to do, in words", () => {
    const draft = emptyDraft();
    expect(validateSection("skills", draft)).toEqual({ skills: "Add at least one skill so we can find matches." });
    expect(validateSection("skills", draft, false)).toEqual({});

    draft.years = "three";
    expect(validateSection("level", draft, false).years).toBe("Enter your years of experience as a number, like 3 or 1.5.");
    draft.years = "75";
    expect(validateSection("level", draft, false).years).toBe("Enter a number from 0 to 60.");

    for (const kind of RULE_KINDS) draft.rules[kind].on = true;
    draft.rules.startup_backed.backers = [];
    draft.rules.posted_within_days.days = "0";
    const errors = validateSection("dealbreakers", draft);
    // The two on/off rules have nothing to fill in, so nothing to get wrong.
    const withValues = RULE_KINDS.filter((k) => k !== "exclude_staffing_agencies" && k !== "exclude_freelance_gigs");
    expect(Object.keys(errors).sort()).toEqual([...withValues].sort());
    const all = Object.values(validateDraft(draft)).join(" ");
    expect(all).not.toMatch(/invalid/i);
    expect(errors.posted_within_days).toBe("Enter a number of days from 1 to 365.");
    expect(errors.min_salary).toBe("Enter a yearly amount in US dollars, like 30000.");
  });

  it("strict is offered, with one line, only where a posting can leave the answer out", () => {
    expect([...STRICT_APPLIES].sort()).toEqual(
      [
        "exclude_industries",
        "location",
        "min_salary",
        "min_salary_usd",
        "posted_within_days",
        "startup_backed",
        "work_eligibility",
        "workplace",
      ],
    );
    for (const kind of STRICT_APPLIES) {
      const text = STRICT_TEXT[kind]!;
      expect(text).toMatch(/^[A-Z].+\.$/);
      expect(text.split(". ").length).toBeLessThanOrEqual(2);
    }
  });
});

describe("storage", () => {
  it("reports damaged data instead of guessing", () => {
    window.localStorage.setItem(PROFILE_KEY, "{not json");
    expect(readProfile()).toEqual({ status: "error", reason: "damaged" });
    window.localStorage.setItem(PROFILE_KEY, JSON.stringify({ version: 9 }));
    expect(readProfile()).toEqual({ status: "error", reason: "damaged" });
    window.localStorage.removeItem(PROFILE_KEY);
    expect(readProfile()).toEqual({ status: "empty" });
  });

  it("treats a record that is the right shape but wrong inside as damaged", () => {
    const good = storedFromDraft(emptyDraft());
    const bad: unknown[] = [
      { ...good, profile: { skills: "Python" } },
      { ...good, profile: { skills: ["x".repeat(65)] } },
      { ...good, profile: { years_experience: 90 } },
      { ...good, profile: { preferences: { workplace: ["office"] } } },
      { ...good, profile: { preferences: { countries: ["ZZ"] } } },
      { ...good, rules: [{ kind: "workplace", strict: false }] },
      { ...good, rules: [{ kind: "posted_within_days", days: 400, strict: false }] },
      { ...good, rules: [{ kind: "something_new", strict: false }] },
      { ...good, rules: [{ kind: "exclude_staffing_agencies" }] },
      { ...good, updated_at: "" },
      { ...good, profile: { field: { id: "law", other: null } } },
      { ...good, profile: { field: { id: "other", other: "" } } },
      { ...good, profile: { field: { id: "data", other: "Data" } } },
      { ...good, rules: [{ kind: "min_salary", amount: -5, currency: "INR", strict: false }] },
      { ...good, version: 3 },
      // A 5a record that can't be read as one.
      { ...good, version: 1, query: 7 },
      { ...good, version: 1, query: null, min_salary_input: { currency: "EUR", amount: 5 } },
    ];
    for (const record of bad) {
      window.localStorage.setItem(PROFILE_KEY, JSON.stringify(record));
      expect(readProfile(), JSON.stringify(record)).toEqual({ status: "error", reason: "damaged" });
    }
    window.localStorage.setItem(PROFILE_KEY, JSON.stringify(good));
    expect(readProfile().status).toBe("ready");
  });

  it("recovers once storage becomes readable again", () => {
    const spy = vi.spyOn(Storage.prototype, "getItem").mockImplementationOnce(() => {
      throw new Error("blocked");
    });
    expect(readProfile()).toEqual({ status: "error", reason: "unreadable" });
    spy.mockRestore();
    expect(readProfile()).toEqual({ status: "empty" });
  });

  it("can tell when a profile has nothing to search with", () => {
    expect(canSearch(storedFromDraft(emptyDraft()))).toBe(false);
    const withField = emptyDraft();
    withField.field = "data";
    expect(canSearch(storedFromDraft(withField))).toBe(true);
    const withSkill = emptyDraft();
    withSkill.skills = ["SQL"];
    expect(canSearch(storedFromDraft(withSkill))).toBe(true);
  });
});

describe("minimum salary in INR (LPA) or USD", () => {
  function salaryDraft(amount: string, currency: "INR" | "USD") {
    const draft = emptyDraft();
    draft.rules.min_salary = { on: true, strict: false, amount, currency };
    return draft;
  }

  it("stores LPA as rupees a year in INR, the currency typed; the server converts", () => {
    const out = storedFromDraft(salaryDraft("12.5", "INR"));
    expect(out.rules).toEqual([
      { kind: "min_salary", amount: 1_250_000, currency: "INR", interval: "year", strict: false },
    ]);
    expect(check(out.rules[0], rulesItemSchema())).toEqual([]);
    expect(draftFromStored(out).rules.min_salary).toMatchObject({ amount: "12.5", currency: "INR" });
  });

  it("stores USD as typed", () => {
    const out = storedFromDraft(salaryDraft("30,000", "USD"));
    expect(out.rules).toEqual([{ kind: "min_salary", amount: 30000, currency: "USD", interval: "year", strict: false }]);
    expect(draftFromStored(out).rules.min_salary).toMatchObject({ amount: "30000", currency: "USD" });
  });

  it("keeps a rule in another currency or per month as it is, unless a new amount is typed", () => {
    const eur: DealbreakerRule = { kind: "min_salary", amount: 4000, currency: "EUR", interval: "month", strict: true };
    const draft = draftFromStored(stored([eur]));
    expect(draft.rules.min_salary).toMatchObject({ on: true, amount: "", other: eur });
    expect(validateSection("dealbreakers", draft)).toEqual({});
    expect(storedFromDraft(draft).rules).toEqual([eur]);
    draft.rules.min_salary.amount = "50000";
    expect(storedFromDraft(draft).rules).toEqual([
      { kind: "min_salary", amount: 50000, currency: "USD", interval: "year", strict: true },
    ]);
  });

  it("shows the US dollar hint with the server's rate", () => {
    const usdPerInr = 1 / 93.93;
    expect(salaryUsd({ on: true, strict: false, amount: "12.5", currency: "INR" }, usdPerInr)).toBe(13308);
    expect(salaryUsd({ on: true, strict: false, amount: "30000", currency: "USD" }, usdPerInr)).toBe(30000);
    expect(salaryUsd({ on: true, strict: false, amount: "eight", currency: "INR" }, usdPerInr)).toBeNull();
  });

  it("asks for the amount in the unit chosen", () => {
    expect(validateSection("dealbreakers", salaryDraft("eight", "INR")).min_salary).toBe(
      "Enter a yearly amount in lakhs, like 8 or 12.5.",
    );
    expect(validateSection("dealbreakers", salaryDraft("8.125", "INR")).min_salary).toBe(
      "Enter a yearly amount in lakhs, like 8 or 12.5.",
    );
    expect(validateSection("dealbreakers", salaryDraft("12.5", "USD")).min_salary).toBe(
      "Enter a yearly amount in US dollars, like 30000.",
    );
    expect(validateSection("dealbreakers", salaryDraft("2500000", "INR")).min_salary).toMatch(/lakhs a year/);
    expect(validateSection("dealbreakers", salaryDraft("8", "INR"))).toEqual({});
    // "12,5" could be 12.5 or 125 lakhs: refused rather than guessed.
    expect(validateSection("dealbreakers", salaryDraft("12,5", "INR")).min_salary).toBe(
      "Enter a yearly amount in lakhs, like 8 or 12.5.",
    );
  });

  it("defaults to the currency of the first country", () => {
    expect(defaultSalaryCurrency(["IN", "US"])).toBe("INR");
    expect(defaultSalaryCurrency(["US", "IN"])).toBe("USD");
    expect(defaultSalaryCurrency([])).toBe("USD");
  });
});

describe("a 5a (version 1) browser record", () => {
  const v1 = {
    version: 1,
    profile: { skills: ["SQL"], years_experience: 2, preferences: { workplace: ["remote"], countries: ["IN"] } },
    rules: [
      { kind: "min_salary_usd", amount: 13308, strict: true },
      { kind: "posted_within_days", days: 30, strict: false },
    ],
    query: "Data engineering",
    min_salary_input: { currency: "INR", amount: 12.5 },
    updated_at: "2026-11-28T10:00:00.000Z",
  };

  it("is read as version 2: the field by name, the salary in the currency typed", () => {
    const read = readStoredProfile(v1)!;
    expect(read.version).toBe(2);
    expect(read.profile.field).toEqual({ id: "data", other: null });
    expect(read.rules).toEqual([
      { kind: "min_salary", amount: 1_250_000, currency: "INR", interval: "year", strict: true },
      { kind: "posted_within_days", days: 30, strict: false },
    ]);
    expect(read.updated_at).toBe(v1.updated_at);
    expect(check(read, schemaFor("StoredProfile"))).toEqual([]);
  });

  it("keeps USD as typed, and a dollar rule with nothing typed as it was", () => {
    expect(readStoredProfile({ ...v1, min_salary_input: { currency: "USD", amount: 30000 } })!.rules[0]).toEqual({
      kind: "min_salary",
      amount: 30000,
      currency: "USD",
      interval: "year",
      strict: true,
    });
    expect(readStoredProfile({ ...v1, min_salary_input: null })!.rules[0]).toMatchObject({ amount: 13308, currency: "USD" });
  });

  it("is read from this browser and saved back as version 2", () => {
    window.localStorage.setItem(PROFILE_KEY, JSON.stringify(v1));
    const state = readProfile();
    expect(state.status).toBe("ready");
    expect(state.status === "ready" && state.stored.version).toBe(2);
    window.localStorage.removeItem(PROFILE_KEY);
  });

  it("maps a known field by name and keeps anything else as Other", () => {
    expect(fieldFromText("Machine learning")).toEqual({ id: "ml_ai", other: null });
    expect(fieldFromText("  full-stack ")).toEqual({ id: "full_stack", other: null });
    expect(fieldFromText("Robotics")).toEqual({ id: "other", other: "Robotics" });
    expect(fieldFromText("  ")).toBeNull();
    expect(fieldFromText(null)).toBeNull();
  });
});

describe("profile fingerprint (for the sign-in prompt)", () => {
  it("ignores case, spacing and order", () => {
    const a = storedFromDraft(filledDraft());
    const b: StoredProfile = {
      ...a,
      profile: {
        ...a.profile,
        skills: ["some  in-house TOOL", "postgresql", " python"],
        preferences: { ...a.profile.preferences, countries: ["DE", "IN"], workplace: ["hybrid", "remote"] },
      },
      rules: [...a.rules].reverse(),
    };
    expect(profileFingerprint(b)).toBe(profileFingerprint(a));
    const other: StoredProfile = { ...a, profile: { ...a.profile, field: { id: "other", other: "Robotics  SOFTWARE" } } };
    const same: StoredProfile = { ...a, profile: { ...a.profile, field: { id: "other", other: "robotics software" } } };
    expect(profileFingerprint(other)).toBe(profileFingerprint(same));
    // A real difference still shows.
    expect(profileFingerprint({ ...b, profile: { ...b.profile, years_experience: 4 } })).not.toBe(profileFingerprint(a));
  });

  it("ignores when it was saved and the API's defaults, and sees any real change", () => {
    const a = storedFromDraft(filledDraft(), new Date("2026-12-01T00:00:00Z"));
    const b = storedFromDraft(filledDraft(), new Date("2026-12-03T00:00:00Z"));
    expect(profileFingerprint(a)).toBe(profileFingerprint(b));
    // The server may echo omitted defaults; a copy with strict left out compares equal.
    const withDefaults: StoredProfile = {
      ...a,
      rules: [{ kind: "posted_within_days", days: 30 } as DealbreakerRule],
    };
    const explicit: StoredProfile = { ...a, rules: [{ kind: "posted_within_days", days: 30, strict: false }] };
    expect(profileFingerprint(withDefaults)).toBe(profileFingerprint(explicit));
    const changed = storedFromDraft({ ...filledDraft(), skills: ["Python"] });
    expect(profileFingerprint(changed)).not.toBe(profileFingerprint(a));
  });
});
