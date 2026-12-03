import { ApiError, api, networkError, toApiError } from "../api";
import type { DailyMatches, DealbreakerRule, ExplanationSentence, SearchProfile, SearchResponse } from "../types";
import { FIXTURE_PROFILE, FIXTURE_RULES, buildFixtures } from "./fixtures";

/** The states a reviewer can ask the test data for (`/matches?state=…`). */
export const SCENARIOS = [
  "default",
  "loading",
  "no-profile",
  "no-matches",
  "all-ruled-out",
  "degraded",
  "stale-posting",
  "no-agencies",
  "error-network",
  "error-auth",
  "error-rate-limit",
] as const;
export type Scenario = (typeof SCENARIOS)[number];

/** The review-state switcher is for development only: a production build ignores `?state=`. */
export const SCENARIOS_ENABLED = process.env.NODE_ENV !== "production";

export function toScenario(value: string | null): Scenario {
  if (!SCENARIOS_ENABLED) return "default";
  return (SCENARIOS as readonly string[]).includes(value ?? "") ? (value as Scenario) : "default";
}

export type MatchesRequest = {
  profile: SearchProfile | null;
  rules: DealbreakerRule[];
  /**
   * Signed in, the API searches with the account's stored profile (and its dealbreakers):
   * nothing is sent but the limit. `profile` and `rules` are then only what the screen shows.
   */
  useStoredProfile?: boolean;
  accessToken?: string | null;
};

/** Where the daily list comes from. 5a ships `fixtures`; `api` is wired for 5c. */
export interface MatchesSource {
  readonly kind: "fixtures" | "api";
  dailyMatches(request: MatchesRequest, signal?: AbortSignal): Promise<DailyMatches>;
}

export class FixtureSource implements MatchesSource {
  readonly kind = "fixtures";

  constructor(
    private readonly scenario: Scenario = "default",
    private readonly delayMs = 450,
  ) {}

  async dailyMatches(_request: MatchesRequest, signal?: AbortSignal): Promise<DailyMatches> {
    if (this.scenario === "loading") return new Promise(() => {});
    await new Promise((resolve) => setTimeout(resolve, this.delayMs));
    if (signal?.aborted) throw new DOMException("aborted", "AbortError");

    const data = buildFixtures();
    switch (this.scenario) {
      case "no-profile":
        return { ...data, profile: null, response: { ...data.response, results: [], ruled_out: [] } };
      case "no-matches":
        return { ...data, response: { ...data.response, results: [], ruled_out: [] } };
      case "all-ruled-out":
        return { ...data, response: { ...data.response, results: [] } };
      case "degraded":
        return { ...data, response: { ...data.response, degraded: ["rerank_unavailable"] } };
      case "stale-posting":
        return stalePosting(data);
      case "no-agencies":
        return noAgencies(data);
      case "error-network":
        throw networkError();
      case "error-auth":
        throw new ApiError("Your session has ended. Sign in again.", 401, "unauthorized");
      case "error-rate-limit":
        throw new ApiError("Too many searches.", 429, "rate_limited");
      default:
        return data;
    }
  }
}

/**
 * A profile without the posting-age dealbreaker, so a posting over a year old can still
 * be a match: the API then ranks it last and marks it stale. Brightwater is 430 days old
 * here, and Lumenfield is no longer ruled out on age.
 */
export const STALE_SCENARIO_RULES: DealbreakerRule[] = FIXTURE_RULES.filter((r) => r.kind !== "posted_within_days");

function stalePosting(data: DailyMatches): DailyMatches {
  const staleId = "0b6f6c1e-5a43-4c1e-9b0e-1d2a3c4b5e03";
  const postedAt = new Date(Date.now() - 430 * 24 * 60 * 60 * 1000).toISOString();
  const others = data.response.results.filter((r) => r.job.id !== staleId);
  const stale = data.response.results.find((r) => r.job.id === staleId)!;
  const results = [
    ...others,
    { ...stale, job: { ...stale.job, posted_at: postedAt, stale_posting: true, age_note: "posted over a year ago" } },
  ].map((r, i) => ({ ...r, rank: i + 1 }));
  const ruled_out = data.response.ruled_out
    .map((r) => ({ ...r, rules: r.rules.filter((b) => b.kind !== "posted_within_days") }))
    .filter((r) => r.rules.length > 0);
  return { ...data, response: { ...data.response, results, ruled_out } };
}

/**
 * The test profile plus "No staffing agencies". The default list keeps a staffing-agency
 * match (Brightwater) on purpose, so that rule can't be in the default profile; here it
 * is, and Brightwater moves to the ruled-out list with the rule it breaks.
 */
export const NO_AGENCIES_SCENARIO_RULES: DealbreakerRule[] = [
  ...FIXTURE_RULES,
  { kind: "exclude_staffing_agencies", strict: false },
];

function noAgencies(data: DailyMatches): DailyMatches {
  const agencyId = "0b6f6c1e-5a43-4c1e-9b0e-1d2a3c4b5e03";
  const agency = data.response.results.find((r) => r.job.id === agencyId)!;
  const results = data.response.results.filter((r) => r.job.id !== agencyId).map((r, i) => ({ ...r, rank: i + 1 }));
  const ruled_out = [
    ...data.response.ruled_out,
    {
      job: agency.job,
      rules: [
        { kind: "exclude_staffing_agencies", rule: "No staffing agencies", outcome: "violates" as const, reason: null },
      ],
    },
  ];
  return { ...data, response: { ...data.response, results, ruled_out } };
}

/** Calls the real API (NEXT_PUBLIC_DATA_SOURCE=api). */
export class ApiSource implements MatchesSource {
  readonly kind = "api";

  async dailyMatches(
    { profile, rules, useStoredProfile, accessToken }: MatchesRequest,
    signal?: AbortSignal,
  ): Promise<DailyMatches> {
    const headers = accessToken ? { Authorization: `Bearer ${accessToken}` } : undefined;
    let result;
    try {
      result = await api.POST("/api/v1/search", {
        body: useStoredProfile ? { limit: 5 } : { profile, rules, limit: 5 },
        headers,
        signal,
      });
    } catch (error) {
      if ((error as Error).name === "AbortError") throw error;
      throw networkError();
    }
    if (!result.data) throw toApiError(result.error, result.response);
    // openapi-fetch widens the `expected_years` tuple to number[]; the schema is a pair.
    const response = result.data as SearchResponse;

    // The LLM sentence is optional: fetch it per job, keep whatever arrives.
    const sentences: Record<string, ExplanationSentence> = {};
    await Promise.all(
      response.results.map(async ({ job }) => {
        try {
          const r = await api.POST("/api/v1/search/explanation", {
            body: useStoredProfile ? { job_id: job.id } : { job_id: job.id, profile, rules },
            headers,
            signal,
          });
          if (r.data) sentences[job.id] = r.data as ExplanationSentence;
        } catch {
          // No sentence is a complete card.
        }
      }),
    );
    return { response, extras: {}, sentences, profile };
  }
}

export function defaultSource(scenario: Scenario): MatchesSource {
  return process.env.NEXT_PUBLIC_DATA_SOURCE === "api" ? new ApiSource() : new FixtureSource(scenario);
}

export { FIXTURE_PROFILE, FIXTURE_RULES };
