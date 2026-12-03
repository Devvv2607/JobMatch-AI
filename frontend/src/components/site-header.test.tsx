import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import Home from "@/app/page";
import { setMode } from "@/lib/account/mode";
import { useJobFeedback } from "@/lib/feedback";
import type { StoredProfile } from "@/lib/profile/model";
import { PROFILE_KEY, loadAccountProfile } from "@/lib/profile/store";
import { expectNoAxeViolations } from "@/test/axe";
import { calls, fakeApi, json } from "@/test/api";
import { router } from "@/test/router";

import { SiteHeader } from "./site-header";

const auth = vi.hoisted(() => ({
  value: null as null | { state: Record<string, unknown>; logout: () => Promise<void> },
}));
vi.mock("@/lib/auth", () => ({ useAuth: () => auth.value, useAuthOptional: () => auth.value }));

const SIGNED_IN = { status: "signed-in", accessToken: "t", user: { id: "u1", email: "asha@example.com" } };
const PROFILE: StoredProfile = {
  version: 2,
  profile: { field: { id: "data", other: null }, skills: ["SQL"] },
  rules: [],
  updated_at: "2026-12-01T00:00:00.000Z",
};
const JOB = "22222222-2222-4222-8222-222222222222";

beforeEach(() => {
  auth.value = null;
});

describe("SiteHeader", () => {
  it("is the same bar everywhere: JobMatch · Matches · Profile, with the current page marked", async () => {
    const { container } = render(<SiteHeader current="profile" skipLabel="Skip" />);
    expect(screen.getByRole("link", { name: "JobMatch" })).toHaveAttribute("href", "/");
    expect(screen.getByRole("link", { name: "Profile" })).toHaveAttribute("aria-current", "page");
    expect(screen.getByRole("link", { name: "Matches" })).not.toHaveAttribute("aria-current");
    await expectNoAxeViolations(container);
  });

  it("shows the email and Sign out when signed in", async () => {
    const logout = vi.fn(async () => {});
    auth.value = { state: SIGNED_IN, logout };
    const { container } = render(<SiteHeader current="matches" skipLabel="Skip" />);
    expect(screen.getByText("asha@example.com")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Sign out" }));
    expect(logout).toHaveBeenCalled();
    await expectNoAxeViolations(container);
  });

  it("offers Sign in when signed out", () => {
    auth.value = { state: { status: "signed-out" }, logout: vi.fn() };
    render(<SiteHeader skipLabel="Skip" />);
    expect(screen.getByRole("link", { name: "Sign in" })).toHaveAttribute("href", "/login");
    expect(screen.queryByRole("button", { name: "Sign out" })).toBeNull();
  });
});

describe("Home ('/')", () => {
  function signedInWith(profile: StoredProfile | null) {
    auth.value = { state: SIGNED_IN, logout: vi.fn() };
    fakeApi.on("GET /api/v1/profile", () =>
      profile ? json(profile) : json({ error: { code: "no_profile", message: "No profile." } }, 404),
    );
    setMode({ kind: "account", userId: "u1", accessToken: "t" });
    return act(() => loadAccountProfile());
  }

  it("goes to today's matches when the account has a profile", async () => {
    await signedInWith(PROFILE);
    render(<Home />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/matches"));
    expect(screen.queryByText(/You’re signed in/)).toBeNull();
  });

  it("goes to onboarding when it has none", async () => {
    await signedInWith(null);
    render(<Home />);
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/onboarding"));
  });

  it("goes to sign-in when signed out", () => {
    auth.value = { state: { status: "signed-out" }, logout: vi.fn() };
    render(<Home />);
    expect(router.replace).toHaveBeenCalledWith("/login");
  });

  it("waits while the session is restored", () => {
    auth.value = { state: { status: "loading" }, logout: vi.fn() };
    setMode({ kind: "pending" });
    render(<Home />);
    expect(router.replace).not.toHaveBeenCalled();
    expect(screen.getByRole("status")).toHaveTextContent("Loading…");
  });
});

describe("Saved / Not for me, signed in", () => {
  beforeEach(() => {
    setMode({ kind: "account", userId: "u1", accessToken: "t" });
    window.localStorage.removeItem(PROFILE_KEY);
  });

  it("is sent to the account, not kept in this browser", async () => {
    fakeApi.on("POST /api/v1/feedback", async (request) => json(((await request.json()) as { items: unknown[] }).items));
    fakeApi.on("DELETE /api/v1/feedback/{job_id}", () => new Response(null, { status: 204 }));
    const { result } = renderHook(() => useJobFeedback(JOB));
    act(() => result.current.dismiss("other", "too far"));
    expect(result.current.current).toMatchObject({ action: "dismissed", reason: "other", note: "too far" });
    await waitFor(() => expect(calls.some((c) => c.method === "POST")).toBe(true));
    expect(calls.find((c) => c.method === "POST")?.body).toMatchObject({
      items: [{ job_id: JOB, action: "dismissed", reason: "other", note: "too far" }],
    });
    act(() => result.current.clear());
    await waitFor(() => expect(calls.some((c) => c.method === "DELETE" && c.path === `/api/v1/feedback/${JOB}`)).toBe(true));
    expect(window.localStorage.length).toBe(0);
  });

  it("puts the mark back, and says so, when the server refuses it", async () => {
    fakeApi.on("POST /api/v1/feedback", () => json({ error: { code: "internal", message: "No." } }, 500));
    const { result } = renderHook(() => useJobFeedback(JOB));
    act(() => result.current.save());
    expect(result.current.current?.action).toBe("saved");
    await waitFor(() => expect(result.current.current).toBeNull());
    expect(result.current.failed).toBe(true);
  });

  it("sends a quick Save then Undo in that order, and ends unsaved", async () => {
    const order: string[] = [];
    let release!: () => void;
    const slow = new Promise<void>((resolve) => (release = resolve));
    fakeApi.on("POST /api/v1/feedback", async (request) => {
      order.push("POST");
      await slow;
      return json(((await request.json()) as { items: unknown[] }).items);
    });
    fakeApi.on("DELETE /api/v1/feedback/{job_id}", () => {
      order.push("DELETE");
      return new Response(null, { status: 204 });
    });
    const { result } = renderHook(() => useJobFeedback(JOB));
    act(() => result.current.save());
    act(() => result.current.clear());
    await act(async () => {});
    // The DELETE waits for the POST to be answered.
    expect(order).toEqual(["POST"]);
    release();
    await waitFor(() => expect(order).toEqual(["POST", "DELETE"]));
    expect(result.current.current).toBeNull();
    expect(result.current.failed).toBe(false);
  });

  it("a failed older change doesn't undo a newer one that worked", async () => {
    let first = true;
    fakeApi.on("POST /api/v1/feedback", async (request) => {
      if (first) {
        first = false;
        return json({ error: { code: "internal", message: "No." } }, 500);
      }
      return json(((await request.json()) as { items: unknown[] }).items);
    });
    const { result } = renderHook(() => useJobFeedback(JOB));
    act(() => result.current.save());
    act(() => result.current.dismiss("location", null));
    await waitFor(() => expect(calls.filter((c) => c.method === "POST")).toHaveLength(2));
    await act(async () => {});
    expect(result.current.current).toMatchObject({ action: "dismissed" });
    expect(result.current.failed).toBe(false);
  });
});
