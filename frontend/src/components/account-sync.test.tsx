import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { DECISIONS_KEY, profileHash, readDecision } from "@/lib/account/migration";
import { currentMode } from "@/lib/account/mode";
import { FEEDBACK_KEY } from "@/lib/feedback";
import type { StoredProfile } from "@/lib/profile/model";
import { PROFILE_KEY, readProfile } from "@/lib/profile/store";
import { expectNoAxeViolations } from "@/test/axe";
import { calls, fakeApi, json } from "@/test/api";

import { AccountSync } from "./account-sync";

type AuthState =
  | { status: "loading" }
  | { status: "signed-out" }
  | { status: "signed-in"; accessToken: string; user: { id: string; email: string } };

const auth = vi.hoisted(() => ({ state: { status: "loading" } as AuthState }));
vi.mock("@/lib/auth", () => ({ useAuth: () => auth }));

const BROWSER: StoredProfile = {
  version: 2,
  profile: {
    field: { id: "data", other: null },
    skills: ["Python", "SQL"],
    years_experience: 3,
    preferences: { workplace: ["remote"], countries: ["IN"], seniority: ["mid"] },
  },
  rules: [{ kind: "posted_within_days", days: 30, strict: false }],
  updated_at: "2026-11-28T10:00:00.000Z",
};

const ACCOUNT: StoredProfile = {
  ...BROWSER,
  profile: { ...BROWSER.profile, field: { id: "backend", other: null }, skills: ["Go"] },
  rules: [],
  updated_at: "2026-11-20T10:00:00.000Z",
};

const USER = { id: "11111111-1111-4111-8111-111111111111", email: "asha@example.com" };
const JOB = "22222222-2222-4222-8222-222222222222";

/** The account's copy on the fake API; PUT replaces it, with the server's own time. */
let accountCopy: StoredProfile | null = null;
let putFails = false;

beforeEach(() => {
  accountCopy = null;
  putFails = false;
  auth.state = { status: "loading" };
  fakeApi.on("GET /api/v1/profile", () =>
    accountCopy ? json(accountCopy) : json({ error: { code: "no_profile", message: "No profile." } }, 404),
  );
  fakeApi.on("PUT /api/v1/profile", async (request) => {
    if (putFails) return json({ error: { code: "storage_unavailable", message: "Storage is unavailable." } }, 503);
    accountCopy = { ...((await request.json()) as StoredProfile), updated_at: "2026-12-03T12:00:00.000Z" };
    return json(accountCopy);
  });
  fakeApi.on("GET /api/v1/feedback", () => json([]));
  // The server's echo of a profile as it would store it: here, as sent.
  fakeApi.on("POST /api/v1/profile/normalized", async (request) => json(await request.json()));
  fakeApi.on("POST /api/v1/feedback", async (request) => json(((await request.json()) as { items: unknown[] }).items));
});

function signIn(rerender: (ui: React.ReactElement) => void) {
  auth.state = { status: "signed-in", accessToken: "token-1", user: USER };
  rerender(<AccountSync />);
}

async function start({ browser, account }: { browser: StoredProfile | null; account: StoredProfile | null }) {
  if (browser) window.localStorage.setItem(PROFILE_KEY, JSON.stringify(browser));
  accountCopy = account;
  const user = userEvent.setup();
  const view = render(<AccountSync />);
  expect(currentMode()).toEqual({ kind: "pending" });
  // Nothing is read while the session is being restored.
  expect(readProfile()).toBeNull();
  act(() => signIn(view.rerender));
  return { user, ...view };
}

describe("on sign-in", () => {
  it("switches the stores to the account and reads its profile", async () => {
    await start({ browser: null, account: ACCOUNT });
    expect(currentMode()).toMatchObject({ kind: "account", userId: USER.id });
    await waitFor(() => expect(readProfile()).toEqual({ status: "ready", stored: ACCOUNT }));
    expect(calls.find((c) => c.path === "/api/v1/profile")?.auth).toBe("Bearer token-1");
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("offers to save a browser-only profile; saving moves it and removes the browser copy", async () => {
    const { user, container } = await start({ browser: BROWSER, account: null });
    const dialog = await screen.findByRole("alertdialog", { name: "Save your profile to your account?" });
    expect(within(dialog).getByRole("region", { name: "This browser’s profile" })).toHaveTextContent(
      "Field: Data (engineering, science, analytics)",
    );
    await expectNoAxeViolations(container);
    await user.click(within(dialog).getByRole("button", { name: "Save to my account" }));
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(accountCopy?.profile).toEqual(BROWSER.profile);
    expect(window.localStorage.getItem(PROFILE_KEY)).toBeNull();
    expect(readDecision(USER.id)).toMatchObject({ hash: profileHash(BROWSER), choice: "browser" });
    expect(readProfile()).toMatchObject({ status: "ready" });
  });

  it("keeps the browser copy, and says so, when the server can't save it", async () => {
    putFails = true;
    const { user } = await start({ browser: BROWSER, account: null });
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Save to my account" }));
    expect(await within(dialog).findByRole("alert")).toHaveTextContent("this browser’s copy is kept");
    expect(window.localStorage.getItem(PROFILE_KEY)).not.toBeNull();
    expect(readDecision(USER.id)).toBeNull();
  });

  it("with two different profiles, shows both and never merges; keeping the account's leaves both copies", async () => {
    const { user, container } = await start({ browser: BROWSER, account: ACCOUNT });
    const dialog = await screen.findByRole("alertdialog", { name: "Which profile do you want to keep?" });
    expect(within(dialog).getByRole("region", { name: "Your account’s profile" })).toHaveTextContent("Skills: Go");
    expect(within(dialog).getByRole("region", { name: "This browser’s profile" })).toHaveTextContent(
      "Skills: Python, SQL",
    );
    await expectNoAxeViolations(container);
    await user.click(within(dialog).getByRole("button", { name: "Keep my account’s profile" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
    expect(accountCopy).toEqual(ACCOUNT);
    expect(window.localStorage.getItem(PROFILE_KEY)).not.toBeNull();
    expect(readDecision(USER.id)).toMatchObject({ hash: profileHash(BROWSER), choice: "account" });
  });

  it("using the browser's replaces the account's whole, not field by field", async () => {
    const { user } = await start({ browser: BROWSER, account: ACCOUNT });
    const dialog = await screen.findByRole("alertdialog");
    await user.click(within(dialog).getByRole("button", { name: "Use this browser’s profile" }));
    await waitFor(() => expect(accountCopy?.profile).toEqual(BROWSER.profile));
    expect(accountCopy?.rules).toEqual(BROWSER.rules);
    expect(window.localStorage.getItem(PROFILE_KEY)).toBeNull();
  });

  it("asks once per browser profile, and again only when the browser copy changes", async () => {
    window.localStorage.setItem(
      DECISIONS_KEY,
      JSON.stringify({ [USER.id]: { hash: profileHash(BROWSER), choice: "not_now", at: "2026-12-01T00:00:00Z" } }),
    );
    const first = await start({ browser: BROWSER, account: ACCOUNT });
    await waitFor(() => expect(readProfile()).toMatchObject({ status: "ready" }));
    await act(async () => {});
    expect(screen.queryByRole("alertdialog")).toBeNull();
    first.unmount();

    // The browser copy changed since: ask again.
    auth.state = { status: "loading" };
    await start({ browser: { ...BROWSER, profile: { ...BROWSER.profile, skills: ["Python", "SQL", "dbt"] } }, account: ACCOUNT });
    expect(await screen.findByRole("alertdialog")).toBeInTheDocument();
  });

  it("doesn't ask when the copies differ only in case, spacing and order", async () => {
    const messy: StoredProfile = {
      ...BROWSER,
      profile: {
        ...BROWSER.profile,
        field: { id: "other", other: "  robotics   SOFTWARE " },
        skills: ["sql", "PYTHON"],
      },
    };
    const tidy: StoredProfile = {
      ...BROWSER,
      profile: { ...BROWSER.profile, field: { id: "other", other: "Robotics software" }, skills: ["Python", "SQL"] },
    };
    await start({ browser: messy, account: tidy });
    await waitFor(() => expect(readDecision(USER.id)).toMatchObject({ choice: "same" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("compares with the server's normalised echo of the browser copy", async () => {
    // Whatever the server normalises that this browser can't, the echo carries: here the
    // fake server renames a skill, and the comparison follows the echo.
    const browser: StoredProfile = { ...BROWSER, profile: { ...BROWSER.profile, skills: ["Postgres"] } };
    const echoed: StoredProfile = { ...BROWSER, profile: { ...BROWSER.profile, skills: ["PostgreSQL"] } };
    fakeApi.on("POST /api/v1/profile/normalized", () => json(echoed));
    await start({ browser, account: { ...echoed, updated_at: "2026-11-01T00:00:00.000Z" } });
    await waitFor(() => expect(readDecision(USER.id)).toMatchObject({ choice: "same" }));
    expect(calls.find((c) => c.path === "/api/v1/profile/normalized")?.auth).toBe("Bearer token-1");
  });

  it("records the same answers in both places without asking", async () => {
    await start({ browser: { ...BROWSER, updated_at: "2026-10-01T00:00:00.000Z" }, account: BROWSER });
    await waitFor(() => expect(readDecision(USER.id)).toMatchObject({ choice: "same" }));
    expect(screen.queryByRole("alertdialog")).toBeNull();
  });

  it("moves saved and hidden jobs into the account, then clears them from the browser", async () => {
    window.localStorage.setItem(
      FEEDBACK_KEY,
      JSON.stringify({
        [JOB]: { job_id: JOB, action: "dismissed", reason: "other", note: " too far ", created_at: "2026-12-01T00:00:00Z" },
        broken: { job_id: "broken", action: "saved", created_at: "x" },
      }),
    );
    await start({ browser: null, account: null });
    await waitFor(() => expect(window.localStorage.getItem(FEEDBACK_KEY)).toBeNull());
    const upload = calls.find((c) => c.method === "POST" && c.path === "/api/v1/feedback");
    // The broken record is left out rather than failing the whole upload.
    expect(upload?.body).toEqual({
      items: [{ job_id: JOB, action: "dismissed", reason: "other", note: "too far", created_at: "2026-12-01T00:00:00Z" }],
    });
  });

  it("uploads more than 500 marks in chunks the API accepts", async () => {
    const marks = Object.fromEntries(
      Array.from({ length: 1201 }, (_, i) => {
        const id = `00000000-0000-4000-8000-${String(i).padStart(12, "0")}`;
        return [id, { job_id: id, action: "saved", reason: null, note: null, created_at: "2026-12-01T00:00:00Z" }];
      }),
    );
    window.localStorage.setItem(FEEDBACK_KEY, JSON.stringify(marks));
    await start({ browser: null, account: null });
    await waitFor(() => expect(window.localStorage.getItem(FEEDBACK_KEY)).toBeNull());
    const sizes = calls
      .filter((c) => c.method === "POST" && c.path === "/api/v1/feedback")
      .map((c) => (c.body as { items: unknown[] }).items.length);
    expect(sizes).toEqual([500, 500, 201]);
  });

  it("goes back to this browser on sign-out", async () => {
    const { rerender } = await start({ browser: null, account: ACCOUNT });
    await waitFor(() => expect(readProfile()).toMatchObject({ status: "ready" }));
    window.localStorage.setItem(PROFILE_KEY, JSON.stringify(BROWSER));
    auth.state = { status: "signed-out" };
    act(() => rerender(<AccountSync />));
    expect(currentMode()).toEqual({ kind: "browser" });
    expect(readProfile()).toEqual({ status: "ready", stored: BROWSER });
  });
});
