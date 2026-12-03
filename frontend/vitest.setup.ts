import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";

import { fakeApi, fakeFetch } from "./src/test/api";
import { router } from "./src/test/router";

// Before any test file imports the API client, which keeps the fetch it is created with.
globalThis.fetch = fakeFetch;

afterEach(async () => {
  cleanup();
  window.localStorage.clear();
  fakeApi.reset();
  const [{ setMode }, { resetAccountProfile }, { resetFxRates }, { resetAccountFeedback }] = await Promise.all([
    import("./src/lib/account/mode"),
    import("./src/lib/profile/store"),
    import("./src/lib/fx"),
    import("./src/lib/feedback"),
  ]);
  setMode({ kind: "browser" });
  resetAccountProfile();
  resetAccountFeedback();
  resetFxRates();
  router.push.mockReset();
  router.replace.mockReset();
  router.back.mockReset();
});

vi.mock("next/navigation", async () => {
  const { router } = await import("./src/test/router");
  return { useRouter: () => router };
});
