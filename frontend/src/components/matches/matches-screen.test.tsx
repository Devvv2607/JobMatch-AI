import { render, screen, within } from "@testing-library/react";
import { act } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { FixtureSource, type Scenario } from "@/lib/data/source";
import { expectNoAxeViolations } from "@/test/axe";

import { MatchesScreen } from "./matches-screen";

vi.mock("@/lib/auth", () => {
  const value = { state: { status: "signed-out" } };
  return { useAuth: () => value, useAuthOptional: () => null };
});

function renderScenario(scenario: Scenario) {
  return render(<MatchesScreen source={new FixtureSource(scenario, 0)} scenario={scenario} />);
}

describe("MatchesScreen with test data", () => {
  it("lists at most five matches, then the ruled-out jobs with their rules", async () => {
    const { container } = renderScenario("default");
    const matches = await screen.findByRole("region", { name: "5 matches" });
    expect(within(matches).getAllByRole("article")).toHaveLength(5);
    expect(screen.getByRole("heading", { name: "Ruled out today" })).toBeInTheDocument();
    expect(screen.getByText("Breaks “Not at: Vantage Dynamics”")).toBeInTheDocument();
    expect(screen.getAllByText(/^Couldn't check/)).toHaveLength(2);
    expect(screen.getByText(/Searched 23,705 postings · updated 3 hours ago/)).toBeInTheDocument();
    expect(screen.getByText(/Test data/)).toBeInTheDocument();
    // Only a one-line summary is live, not the list itself.
    expect(screen.getByText("5 matches today, 8 ruled out.")).toHaveAttribute("aria-live", "polite");
    expect(matches.closest("[aria-live]")).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("shows a loading state with a status message", async () => {
    const { container } = renderScenario("loading");
    expect(screen.getByRole("status")).toHaveTextContent("Finding today’s matches");
    expect(container.querySelector("[aria-busy='true']")).not.toBeNull();
    await expectNoAxeViolations(container);
  });

  it.each<[Scenario, RegExp]>([
    ["no-profile", /Tell us what you’re looking for/],
    ["no-matches", /No new matches today/],
    ["all-ruled-out", /Nothing passed your dealbreakers today/],
  ])("empty state %s", async (scenario, heading) => {
    const { container } = renderScenario(scenario);
    expect(await screen.findByRole("heading", { name: heading })).toBeInTheDocument();
    await expectNoAxeViolations(container);
  });

  it.each<[Scenario, RegExp, string]>([
    ["error-network", /Can’t reach JobMatch/, "Try again"],
    ["error-rate-limit", /Too many searches/, "Try again"],
    ["error-auth", /Your session has ended/, "Sign in"],
  ])("error state %s", async (scenario, heading, action) => {
    const { container } = renderScenario(scenario);
    const alert = await screen.findByRole("alert");
    expect(within(alert).getByRole("heading", { name: heading })).toBeInTheDocument();
    // The action sits beside the alert (same box), not inside the announced region.
    expect(within(alert).queryByText(action)).toBeNull();
    expect(within(alert.parentElement!).getByText(action)).toBeInTheDocument();
    await expectNoAxeViolations(container);
  });

  it("stale-posting state: the stale match comes last with the API's note", async () => {
    const { container } = renderScenario("stale-posting");
    const matches = await screen.findByRole("region", { name: "5 matches" });
    const cards = within(matches).getAllByRole("article");
    expect(cards[4]).toHaveTextContent("Brightwater Talent Partners");
    expect(cards[4]).toHaveTextContent("Old posting: posted over a year ago");
    expect(screen.getAllByText(/Old posting/)).toHaveLength(1);
    // The ruled-out list takes a stale posting's age from the API's note too.
    expect(screen.getByText("Posted over a year ago")).toBeInTheDocument();
    expect(screen.queryByText(/Posted 2 years ago/)).toBeNull();
    await expectNoAxeViolations(container);
  });

  it("each broken rule links to that dealbreaker on the profile page", async () => {
    renderScenario("default");
    await screen.findByRole("region", { name: "5 matches" });
    const level = screen.getByRole("link", { name: "Edit this dealbreaker: Level" });
    expect(level).toHaveAttribute("href", "/profile?edit=seniority");
    const places = screen.getAllByRole("link", { name: "Edit this dealbreaker: Places" });
    expect(places).toHaveLength(2);
    for (const link of places) expect(link).toHaveAttribute("href", "/profile?edit=location");
    expect(screen.getByRole("link", { name: "Edit this dealbreaker: No freelance or gig work" })).toBeInTheDocument();
  });

  it("no-agencies state: the staffing agency is ruled out with its rule", async () => {
    const { container } = renderScenario("no-agencies");
    const matches = await screen.findByRole("region", { name: "4 matches" });
    expect(within(matches).queryByText(/Brightwater/)).toBeNull();
    expect(screen.getByText("Breaks “No staffing agencies”")).toBeInTheDocument();
    await expectNoAxeViolations(container);
  });

  it("rate limit: says how long to wait and counts down on a disabled Try again", async () => {
    // Fake time only: with real time leaking in (shouldAdvanceTime), a slow run under load
    // ticked the countdown past the asserted values. findByRole polls on the real clock,
    // so the fixture's pending work is flushed through the fake one instead.
    vi.useFakeTimers();
    try {
      renderScenario("error-rate-limit");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      const alert = screen.getByRole("alert");
      expect(within(alert).getByText("Wait 30 seconds, then try again.")).toBeInTheDocument();
      const button = within(alert.parentElement!).getByRole("button", { name: "Try again" });
      expect(button).toBeDisabled();
      expect(button).toHaveTextContent("Try again in 30s");
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_000);
      });
      expect(button).toHaveTextContent("Try again in 20s");
      // The countdown is hidden from screen readers; only the end is announced.
      expect(document.getElementById("retry-wait")).toHaveTextContent(/^$/);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(20_000);
      });
      expect(button).toBeEnabled();
      expect(button).toHaveTextContent(/^Try again$/);
      expect(screen.getByText("You can try again now.")).toHaveAttribute("aria-live", "polite");
    } finally {
      vi.useRealTimers();
    }
  });

  it("says quietly when a stage was skipped", async () => {
    renderScenario("degraded");
    expect(await screen.findByText(/relevance re-check was skipped/)).toBeInTheDocument();
  });
});
