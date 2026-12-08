import { act, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { buildFixtures } from "@/lib/data/fixtures";
import { ApiError } from "@/lib/api";
import type { MatchesRequest, MatchesSource } from "@/lib/data/source";
import { setMode } from "@/lib/account/mode";
import { ApiSource } from "@/lib/data/source";
import type { StoredProfile } from "@/lib/profile/model";
import { loadAccountProfile } from "@/lib/profile/store";
import { calls as apiCalls, fakeApi, json } from "@/test/api";

import { MatchesScreen } from "./matches-screen";

vi.mock("@/lib/auth", () => {
  const value = { state: { status: "signed-in", accessToken: "t" } };
  return { useAuth: () => value, useAuthOptional: () => null };
});

/** Signed in as user u1, whose account holds `profile` (or nothing). */
async function signedInWith(profile: StoredProfile | null) {
  fakeApi.on("GET /api/v1/profile", () =>
    profile ? json(profile) : json({ error: { code: "no_profile", message: "No profile." } }, 404),
  );
  setMode({ kind: "account", userId: "u1", accessToken: "t" });
  await act(() => loadAccountProfile());
}

function apiSource() {
  const calls: MatchesRequest[] = [];
  const source: MatchesSource = {
    kind: "api",
    dailyMatches: async (request) => {
      calls.push(request);
      return buildFixtures();
    },
  };
  return { source, calls };
}

describe("MatchesScreen against the API", () => {
  it("asks for a profile, and doesn't search, when the account has none", async () => {
    await signedInWith(null);
    const { source, calls } = apiSource();
    render(<MatchesScreen source={source} scenario="default" />);
    expect(screen.getByRole("heading", { name: /Tell us what you’re looking for/ })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Set up your profile" })).toHaveAttribute("href", "/onboarding");
    // Signed in, the profile goes to the account, not this device.
    expect(screen.getByText(/it’s saved to your account\./)).toBeInTheDocument();
    expect(screen.queryByText(/this device/)).toBeNull();
    expect(calls).toHaveLength(0);
  });

  it("treats a profile with no skills and no field as no profile, and doesn't search", async () => {
    await signedInWith({
      version: 2,
      profile: { field: null, skills: [], years_experience: null, preferences: { workplace: [], countries: [], seniority: [] } },
      rules: [],
      updated_at: "2026-11-28T00:00:00.000Z",
    });
    const { source, calls } = apiSource();
    render(<MatchesScreen source={source} scenario="default" />);
    expect(screen.getByRole("heading", { name: /Tell us what you’re looking for/ })).toBeInTheDocument();
    expect(calls).toHaveLength(0);
  });

  it("waits as long as the API's Retry-After says when rate-limited", async () => {
    await signedInWith({
      version: 2,
      profile: { skills: ["SQL"], years_experience: null, preferences: {} },
      rules: [],
      updated_at: "2026-11-28T00:00:00.000Z",
    });
    const source: MatchesSource = {
      kind: "api",
      dailyMatches: async () => {
        throw new ApiError("Too many requests", 429, "rate_limited", {}, 47);
      },
    };
    render(<MatchesScreen source={source} scenario="default" />);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Wait 47 seconds, then try again.");
    expect(screen.getByRole("button", { name: "Try again" })).toHaveTextContent("Try again in 47s");
  });

  it("searches with the account's stored profile, sending none of it", async () => {
    const saved: StoredProfile = {
      version: 2,
      profile: {
        field: { id: "other", other: "Systems programming" },
        skills: ["Rust"],
        years_experience: 4,
        preferences: { workplace: ["remote"], countries: [], seniority: [] },
      },
      rules: [{ kind: "workplace", allowed: ["remote"], strict: true }],
      updated_at: "2026-11-28T00:00:00.000Z",
    };
    await signedInWith(saved);
    const { source, calls } = apiSource();
    render(<MatchesScreen source={source} scenario="default" />);
    await screen.findByRole("region", { name: "5 matches" });
    expect(calls).toEqual([
      { profile: saved.profile, rules: saved.rules, useStoredProfile: true, savedAt: saved.updated_at, accessToken: "t" },
    ]);
  });

  it("ApiSource posts only the limit when the server is to use the stored profile", async () => {
    fakeApi.on("POST /api/v1/search", () => json({ error: { code: "rate_limited", message: "Slow down." } }, 429));
    const request = { profile: { skills: ["Rust"] }, rules: [], useStoredProfile: true, accessToken: "t" };
    await expect(new ApiSource().dailyMatches(request)).rejects.toThrow("Slow down.");
    const search = apiCalls.find((c) => c.path === "/api/v1/search")!;
    expect(search.body).toEqual({ limit: 5 });
    expect(search.auth).toBe("Bearer t");
  });
});
