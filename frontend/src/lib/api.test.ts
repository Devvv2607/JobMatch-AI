import { describe, expect, it } from "vitest";

import { toApiError } from "./api";

const envelope = { error: { code: "rate_limited", message: "Too many requests", details: [] } };

describe("toApiError", () => {
  it("keeps the server's Retry-After, in whole seconds", () => {
    const response = new Response(null, { status: 429, headers: { "Retry-After": "47" } });
    expect(toApiError(envelope, response).retryAfterS).toBe(47);
  });

  it("has no wait when the header is missing or not a number", () => {
    expect(toApiError(envelope, new Response(null, { status: 429 })).retryAfterS).toBeNull();
    const bad = new Response(null, { status: 429, headers: { "Retry-After": "soon" } });
    expect(toApiError(envelope, bad).retryAfterS).toBeNull();
  });
});
