import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { setMode } from "@/lib/account/mode";
import type { ParseStatus, ResumeSettings } from "@/lib/resume";
import { expectNoAxeViolations } from "@/test/axe";
import { calls, fakeApi, json } from "@/test/api";
import { router } from "@/test/router";

import { ResumeFlow } from "./resume-flow";
import { ResumeSection } from "./resume-section";

const auth = vi.hoisted(() => ({
  state: { status: "signed-in", accessToken: "t", user: { id: "u1", email: "asha@example.com" } } as {
    status: string;
    accessToken?: string;
    user?: { id: string; email: string };
  },
  logout: vi.fn(async () => {}),
}));
vi.mock("@/lib/auth", () => ({ useAuth: () => auth, useAuthOptional: () => auth }));

const RID = "11111111-1111-4111-8111-111111111111";
const TEXT = "Asha Verma\nData Engineer | Corvane Systems\nJan 2022 – Present\nSkills\nPython, SQL\n";

let settings: ResumeSettings;
let parses: ParseStatus[];
let localAvailable: boolean;

function parse(status: string, extra: Partial<ParseStatus> = {}): ParseStatus {
  return {
    resume_id: RID,
    parse_id: "p1",
    status,
    step: null,
    reason: null,
    message: null,
    provider: "groq",
    llm_provider: null,
    expires_at: "2026-12-12T00:00:00Z",
    ...extra,
  } as ParseStatus;
}

const span = (quote: string) => ({ start: TEXT.indexOf(quote), end: TEXT.indexOf(quote) + quote.length });

const REVIEWING = parse("reviewing", {
  text: TEXT,
  high_confidence: 2,
  low_confidence: 1,
  result: {
    items: [
      { id: "r1", field: "skill", value: "Python", quote: "Python", span: span("Python"), source: "rule", confidence: "high" },
      { id: "r2", field: "skill", value: "SQL", quote: "SQL", span: span("SQL"), source: "rule", confidence: "high" },
      {
        id: "l1",
        field: "employer",
        value: "Corvane Systems",
        quote: "Corvane Systems",
        span: span("Corvane Systems"),
        source: "llm",
        confidence: "low",
        note: "span_corrected",
      },
    ],
    hidden: [{ kind: "white", span: { start: 0, end: 5 }, text: "Kubernetes Rust" }],
    notes: [],
    pages: 1,
    text_chars: TEXT.length,
  },
} as Partial<ParseStatus>);

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  auth.state = { status: "signed-in", accessToken: "t", user: { id: "u1", email: "asha@example.com" } };
  settings = { parse_provider: null, delete_original_after_parse: false };
  parses = [];
  router.push.mockClear();
  localAvailable = true;
  fakeApi.on("GET /api/v1/resumes/options", () => json({ local_available: localAvailable }));
  fakeApi.on("GET /api/v1/me/settings", () => json(settings));
  fakeApi.on("PUT /api/v1/me/settings", async (request) => {
    settings = (await request.json()) as ResumeSettings;
    return json(settings);
  });
  fakeApi.on("GET /api/v1/resumes", () =>
    json({ confirmed_id: null, has_original: false, pending_id: parses.length ? RID : null }),
  );
  fakeApi.on("POST /api/v1/resumes", () => {
    parses = [parse("queued"), parse("extracting", { step: "details" }), REVIEWING];
    return json({ resume_id: RID, parse_id: "p1", status: "queued" }, 202);
  });
  fakeApi.on("GET /api/v1/resumes/{id}/parse", () => json(parses.length > 1 ? parses.shift() : parses[0]));
  fakeApi.on("POST /api/v1/resumes/{id}/confirm", () => json({ version: 2, profile: {}, rules: [], updated_at: "x" }));
  fakeApi.on("GET /api/v1/profile", () => json({ error: { code: "no_profile", message: "No profile." } }, 404));
  setMode({ kind: "account", userId: "u1", accessToken: "t" });
});

afterEach(() => {
  vi.useRealTimers();
  fakeApi.reset();
});

const PDF = () => new File(["%PDF-1.7 fictional"], "cv.pdf", { type: "application/pdf" });

describe("Resume flow", () => {
  it("asks how the resume is read, with no default, before uploading", async () => {
    render(
      <main>
        <ResumeFlow />
      </main>,
    );
    const groq = await screen.findByRole("radio", { name: "Read it with Groq (fast)" });
    const local = screen.getByRole("radio", { name: "Read it on this server only (slower)" });
    expect(groq).not.toBeChecked();
    expect(local).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Read my resume" })).toBeDisabled();
    expect(screen.getByText(/Sent to Groq only to read it, with your name and contact details hidden/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Groq’s privacy policy" })).toHaveAttribute(
      "href",
      "https://groq.com/privacy-policy/",
    );
    expect(screen.queryByText(/doesn’t keep|does not keep|retain/i)).not.toBeInTheDocument();
    await expectNoAxeViolations(document.body);
  });

  it("saves the choice, uploads, shows progress, then the review screen", async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ResumeFlow />);
    await user.click(await screen.findByRole("radio", { name: "Read it on this server only (slower)" }));
    await user.upload(screen.getByLabelText("Your resume"), PDF());
    await user.click(screen.getByRole("button", { name: "Read my resume" }));
    expect(settings.parse_provider).toBe("local");
    const upload = calls.find((c) => c.method === "POST" && c.path === "/api/v1/resumes");
    expect(upload?.auth).toBe("Bearer t");
    expect(await screen.findByText("Waiting to start…")).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1600);
    });
    expect(await screen.findByText(/Reading your resume… Picking out/)).toBeInTheDocument();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1600);
    });
    expect(await screen.findByRole("heading", { name: "Check what we found" })).toBeInTheDocument();
  });

  it("confirms only the confident fields at once; the rest one by one, then saves", async () => {
    parses = [REVIEWING];
    settings = { parse_provider: "groq", delete_original_after_parse: false };
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ResumeFlow />);
    await screen.findByRole("heading", { name: "Check what we found" });
    expect(screen.getByText(/2 fields we’re confident about, 1 to check one by one/)).toBeInTheDocument();
    const save = screen.getByRole("button", { name: "Save to my profile" });
    expect(save).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Confirm all 2 confident fields" }));
    expect(save).toBeDisabled();
    expect(screen.getByText("1 field still to check.")).toBeInTheDocument();
    // The low-confidence employer is shown with its snippet and handled on its own.
    const employer = screen.getByRole("group", { name: "Employer: Corvane Systems" });
    expect(screen.getByText(/different place than expected/)).toBeInTheDocument();
    await user.click(within(employer).getByRole("button", { name: "Remove" }));
    expect(save).toBeEnabled();
    await user.click(save);
    const confirm = calls.find((c) => c.path.endsWith("/confirm"));
    expect(confirm?.body).toEqual({
      items: [
        { id: "r1", field: "skill", value: "Python" },
        { id: "r2", field: "skill", value: "SQL" },
      ],
      removed: ["l1"],
      include_internships: false,
    });
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/profile?resume=saved"));
  });

  it("shows hidden text only when asked", async () => {
    parses = [REVIEWING];
    settings = { parse_provider: "groq", delete_original_after_parse: false };
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ResumeFlow />);
    await screen.findByText(/text you can’t see \(1 place/);
    expect(screen.queryByText(/Kubernetes Rust/)).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show it" }));
    expect(screen.getByText(/Kubernetes Rust/)).toBeInTheDocument();
  });

  it("after a timeout on this server: Try again keeps the choice, Switch to Groq says it changes it", async () => {
    parses = [parse("failed", { reason: "timeout", provider: "local", message: "x" })];
    settings = { parse_provider: "local", delete_original_after_parse: false };
    const retries: unknown[] = [];
    fakeApi.on("POST /api/v1/resumes/{id}/retry", async (request) => {
      retries.push(await request.json());
      parses = [REVIEWING];
      return json(parse("queued"));
    });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ResumeFlow />);
    expect(await screen.findByText("Reading your resume took too long.")).toBeInTheDocument();
    expect(screen.getByText(/changes your saved choice to Groq/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Switch to Groq (faster)" }));
    expect(retries).toEqual([{ switch_to_groq: true }]);
  });

  it("offers no retry for a file problem", async () => {
    parses = [parse("failed", { reason: "scanned", message: "This PDF looks like a scan." })];
    settings = { parse_provider: "groq", delete_original_after_parse: false };
    render(<ResumeFlow />);
    expect(await screen.findByText("This PDF looks like a scan.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Try again" })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Upload another file" })).toBeInTheDocument();
  });

  it("asks what to do when no name was found", async () => {
    parses = [parse("needs_choice", { reason: "name_not_found" })];
    settings = { parse_provider: "groq", delete_original_after_parse: false };
    const choices: unknown[] = [];
    fakeApi.on("POST /api/v1/resumes/{id}/continue", async (request) => {
      choices.push(await request.json());
      parses = [REVIEWING];
      return json(parse("queued"));
    });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ResumeFlow />);
    await user.click(await screen.findByRole("button", { name: "Use our rules only" }));
    expect(choices).toEqual([{ choice: "rules_only" }]);
    expect(await screen.findByRole("heading", { name: "Check what we found" })).toBeInTheDocument();
  });

  it("a parse stuck waiting can be dropped for another upload", async () => {
    parses = [parse("queued")];
    settings = { parse_provider: "groq", delete_original_after_parse: false };
    let discarded = false;
    fakeApi.on("DELETE /api/v1/resumes/pending", () => {
      discarded = true;
      parses = [];
      return new Response(null, { status: 204 });
    });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ResumeFlow />);
    await screen.findByText("Waiting to start…");
    await user.click(screen.getByRole("button", { name: "Upload another file" }));
    expect(discarded).toBe(true);
    expect(await screen.findByLabelText("Your resume")).toBeInTheDocument();
  });

  it("without a local model, shows this-server-only as not available, and Groq still works", async () => {
    localAvailable = false;
    settings = { parse_provider: "local", delete_original_after_parse: false };
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(
      <main>
        <ResumeFlow />
      </main>,
    );
    const local = await screen.findByRole("radio", { name: "Read it on this server only (slower)" });
    expect(local).toBeDisabled();
    expect(local).not.toBeChecked();
    expect(screen.getByText("Not available on this setup yet.")).toBeInTheDocument();
    // The saved "local" isn't used: the upload waits for a choice that works here.
    expect(screen.getByRole("button", { name: "Read my resume" })).toBeDisabled();
    await expectNoAxeViolations(document.body);
    await user.click(screen.getByRole("radio", { name: "Read it with Groq (fast)" }));
    expect(screen.getByRole("radio", { name: "Read it with Groq (fast)" })).toBeChecked();
  });

  it("without a local model, the name question doesn't offer this server", async () => {
    localAvailable = false;
    parses = [parse("needs_choice", { reason: "name_not_found" })];
    settings = { parse_provider: "groq", delete_original_after_parse: false };
    render(<ResumeFlow />);
    expect(await screen.findByRole("button", { name: "Use our rules only" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Read it on this server only" })).not.toBeInTheDocument();
    expect(screen.getByText(/Reading it on this server only: Not available on this setup yet/)).toBeInTheDocument();
  });

  it("signed out, asks to sign in", () => {
    auth.state = { status: "signed-out" };
    render(<ResumeFlow />);
    expect(screen.getByText(/Reading a resume needs an account/)).toBeInTheDocument();
  });
});

describe("Resume section on the profile page", () => {
  it("shows the confirmed resume, deletes the original and changes the settings", async () => {
    settings = { parse_provider: "groq", delete_original_after_parse: false };
    fakeApi.on("GET /api/v1/resumes", () =>
      json({
        confirmed_id: RID,
        confirmed_filename: "cv.pdf",
        confirmed_at: "2026-12-04T10:00:00Z",
        has_original: true,
        pending_id: null,
      }),
    );
    fakeApi.on("DELETE /api/v1/resumes/original", () => new Response(null, { status: 204 }));
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(<ResumeSection />);
    expect(await screen.findByText("cv.pdf")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Delete the original file" }));
    expect(await screen.findByText(/The original file is deleted. What you confirmed stays/)).toBeInTheDocument();
    await user.click(screen.getByRole("radio", { name: "Read it on this server only (slower)" }));
    await waitFor(() => expect(settings.parse_provider).toBe("local"));
    await user.click(screen.getByRole("switch", { name: "Delete the original file once I confirm" }));
    await waitFor(() => expect(settings.delete_original_after_parse).toBe(true));
  });
});
