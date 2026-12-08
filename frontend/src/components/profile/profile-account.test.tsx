import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setMode } from "@/lib/account/mode";
import type { StoredProfile } from "@/lib/profile/model";
import { PROFILE_KEY, loadAccountProfile } from "@/lib/profile/store";
import { expectNoAxeViolations } from "@/test/axe";
import { calls, fakeApi, json } from "@/test/api";
import { router } from "@/test/router";

import { Profile, removedText } from "./profile-screen";

const auth = vi.hoisted(() => ({
  state: { status: "signed-in", accessToken: "t", user: { id: "u1", email: "asha@example.com" } },
  logout: vi.fn(async () => {}),
}));
vi.mock("@/lib/auth", () => ({ useAuth: () => auth, useAuthOptional: () => auth }));

const SAVED: StoredProfile = {
  version: 2,
  profile: {
    field: { id: "other", other: "Robotics" },
    skills: ["C++"],
    years_experience: 2,
    preferences: { workplace: [], countries: ["DE"], seniority: [] },
  },
  rules: [{ kind: "min_salary", amount: 4000, currency: "EUR", interval: "month", strict: false }],
  updated_at: "2026-12-01T00:00:00.000Z",
};

let account: StoredProfile | null = SAVED;

beforeEach(async () => {
  account = SAVED;
  auth.logout.mockClear();
  fakeApi.on("GET /api/v1/profile", () =>
    account ? json(account) : json({ error: { code: "no_profile", message: "No profile." } }, 404),
  );
  fakeApi.on("PUT /api/v1/profile", async (request) => {
    account = { ...((await request.json()) as StoredProfile), updated_at: "2026-12-03T00:00:00.000Z" };
    return json(account);
  });
  fakeApi.on("GET /api/v1/resumes/options", () => json({ local_available: true }));
  fakeApi.on("GET /api/v1/me/settings", () => json({ parse_provider: null, delete_original_after_parse: false }));
  fakeApi.on("GET /api/v1/resumes", () => json({ confirmed_id: null, has_original: false, pending_id: null }));
  setMode({ kind: "account", userId: "u1", accessToken: "t" });
  await act(() => loadAccountProfile());
});

function setup() {
  const user = userEvent.setup();
  return { user, ...render(<Profile />) };
}

describe("Profile page, signed in", () => {
  it("shows the account's profile, the field of your own, and the salary as stored", () => {
    setup();
    expect(screen.getByText("Saved to your account, so it’s there wherever you sign in.")).toBeInTheDocument();
    expect(screen.getByText("Robotics")).toBeInTheDocument();
    expect(screen.getByText("At least EUR 4,000 a month")).toBeInTheDocument();
    expect(screen.getByText(/no sign-in for 12 months are deleted/)).toBeInTheDocument();
  });

  it("saves an edit to the account, not to this browser", async () => {
    const { user } = setup();
    await user.click(screen.getByRole("button", { name: "Edit skills" }));
    await user.type(screen.getByRole("combobox", { name: "Your skills" }), "ROS{Enter}");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(account?.profile.skills).toEqual(["C++", "ROS"]);
    // The salary rule in euros a month was kept as it was.
    expect(account?.rules).toEqual(SAVED.rules);
    expect(calls.find((c) => c.method === "PUT")?.auth).toBe("Bearer t");
    expect(window.localStorage.getItem(PROFILE_KEY)).toBeNull();
  });

  it("says why, and keeps the changes, when the account can't save", async () => {
    fakeApi.on("PUT /api/v1/profile", () =>
      json({ error: { code: "storage_unavailable", message: "Saving is unavailable right now." } }, 503),
    );
    const { user } = setup();
    await user.click(screen.getByRole("button", { name: "Edit skills" }));
    await user.type(screen.getByRole("combobox", { name: "Your skills" }), "ROS{Enter}");
    await user.click(screen.getByRole("button", { name: "Save" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("We couldn’t save your profile to your account.");
    expect(alert).toHaveTextContent("Saving is unavailable right now.");
    expect(screen.getByRole("button", { name: "Remove ROS" })).toBeInTheDocument();
  });

  it("Delete my data asks first, deletes on the server, says what went, and keeps you signed in", async () => {
    fakeApi.on("DELETE /api/v1/me/data", () => {
      account = null;
      return json({ profile: 1, feedback: 3, tasks: 0, other_rows: 0, cached_items: 2, account_deleted: false });
    });
    const { user, container } = setup();
    await user.click(screen.getByRole("button", { name: "Delete my data" }));
    const dialog = screen.getByRole("alertdialog", { name: "Delete your data?" });
    expect(dialog).toHaveTextContent("You stay signed in.");
    await expectNoAxeViolations(container);
    await user.click(within(dialog).getByRole("button", { name: "Delete my data" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Deleted your profile and dealbreakers, 3 saved or hidden jobs and 2 cached items. You’re still signed in.",
    );
    expect(screen.getByRole("heading", { name: "No profile yet" })).toBeInTheDocument();
    expect(auth.logout).not.toHaveBeenCalled();
  });

  it("Delete my account is a separate button with its own clear confirmation", async () => {
    fakeApi.on("DELETE /api/v1/me", () => new Response(null, { status: 204 }));
    const { user, container } = setup();
    await user.click(screen.getByRole("button", { name: "Delete my account" }));
    const dialog = screen.getByRole("alertdialog", { name: "Delete your account?" });
    expect(dialog).toHaveTextContent("asha@example.com");
    expect(dialog).toHaveTextContent("signed out everywhere");
    expect(within(dialog).getByRole("button", { name: "Keep my account" })).toHaveFocus();
    await expectNoAxeViolations(container);

    await user.click(within(dialog).getByRole("button", { name: "Keep my account" }));
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);

    await user.click(screen.getByRole("button", { name: "Delete my account" }));
    await user.click(screen.getByRole("button", { name: "Delete my account for good" }));
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login?deleted=1"));
    expect(calls.find((c) => c.method === "DELETE")?.path).toBe("/api/v1/me");
    expect(auth.logout).toHaveBeenCalled();
  });

  it("reports a failed account deletion and stays", async () => {
    fakeApi.on("DELETE /api/v1/me", () => json({ error: { code: "internal", message: "Something broke." } }, 500));
    const { user } = setup();
    await user.click(screen.getByRole("button", { name: "Delete my account" }));
    await user.click(screen.getByRole("button", { name: "Delete my account for good" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("We couldn’t delete your account.");
    expect(auth.logout).not.toHaveBeenCalled();
    expect(router.replace).not.toHaveBeenCalled();
  });
});

describe("a salary currency that left the rate table", () => {
  const RETIRED: StoredProfile = {
    ...SAVED,
    rules: [{ kind: "min_salary", amount: 50_000, currency: "XYZ", interval: "month", strict: false }],
  };

  it("still loads, says to re-enter it, and asks for it before saving", async () => {
    account = RETIRED;
    await act(() => loadAccountProfile());
    const { user, container } = setup();
    expect(screen.getByText("At least XYZ 50,000 a month")).toBeInTheDocument();
    expect(
      await screen.findByText(/This currency is no longer supported, please re-enter your minimum salary\./),
    ).toBeInTheDocument();
    await expectNoAxeViolations(container);

    await user.click(screen.getByRole("button", { name: "Edit dealbreakers" }));
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(
      (await screen.findAllByText("This currency is no longer supported, please re-enter your minimum salary.")).length,
    ).toBeGreaterThan(0);
    expect(calls.some((c) => c.method === "PUT")).toBe(false);

    await user.type(screen.getByRole("textbox", { name: "At least" }), "30000");
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Saved.")).toBeInTheDocument();
    expect(account?.rules).toEqual([
      { kind: "min_salary", amount: 30000, currency: "USD", interval: "year", strict: false },
    ]);
  });
});

describe("removedText", () => {
  it("names what was deleted, and says when there was nothing", () => {
    const none = {
      profile: 0,
      feedback: 0,
      tasks: 0,
      resumes: 0,
      resume_files: 0,
      other_rows: 0,
      cached_items: 0,
      account_deleted: false,
    };
    expect(removedText(none)).toBe("There was nothing stored to delete. You’re still signed in.");
    expect(removedText({ ...none, feedback: 1 })).toBe("Deleted 1 saved or hidden job. You’re still signed in.");
    expect(removedText({ ...none, resumes: 2, resume_files: 1 })).toBe(
      "Deleted 2 resumes and their files. You’re still signed in.",
    );
  });
});
