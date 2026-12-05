import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import type { FxRates } from "@/lib/fx";

/**
 * A fake API for component tests. The app's API client keeps the `fetch` it was created
 * with, so vitest.setup.ts installs `fakeFetch` once, before anything imports it, and
 * tests add routes with `fakeApi.on`. Unknown routes answer 404, so a test never reaches
 * the network. GET /api/v1/fx answers from the backend's own rate table, the one source
 * of exchange rates.
 */
type Handler = (request: Request) => Response | Promise<Response>;

const routes = new Map<string, Handler>();
export const calls: { method: string; path: string; body: unknown; auth: string | null }[] = [];

export function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(body === undefined ? null : JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json", ...headers },
  });
}

/** The backend's fx_rates.yaml as GET /api/v1/fx gives it. */
export function backendRates(): FxRates {
  const table = readFileSync(resolve(__dirname, "../../../backend/app/ingest/data/fx_rates.yaml"), "utf8");
  const perEur: Record<string, number> = {};
  for (const [, code, value] of table.matchAll(/^ {2}([A-Z]{3}): ([0-9.]+)/gm)) perEur[code!] = Number(value);
  const usd = perEur.USD!;
  return {
    as_of: /^date: "([0-9-]+)"/m.exec(table)![1]!,
    source: "European Central Bank reference rates",
    usd_per_unit: Object.fromEntries(Object.entries(perEur).map(([code, rate]) => [code, usd / rate])),
    intervals: ["year", "month"],
  };
}

function defaults() {
  routes.clear();
  routes.set("GET /api/v1/fx", () => json(backendRates()));
}
defaults();

export const fakeApi = {
  /** `route` is "METHOD /path"; a path segment `{id}` matches anything. */
  on(route: string, handler: Handler) {
    routes.set(route, handler);
  },
  reset() {
    defaults();
    calls.length = 0;
  },
};

function match(method: string, path: string): Handler | undefined {
  const exact = routes.get(`${method} ${path}`);
  if (exact) return exact;
  for (const [route, handler] of routes) {
    const [m, pattern] = route.split(" ");
    if (m !== method || !pattern?.includes("{")) continue;
    const re = new RegExp(`^${pattern.replace(/\{[^}]+\}/g, "[^/]+")}$`);
    if (re.test(path)) return handler;
  }
  return undefined;
}

/** JSON bodies as objects; anything else (an uploaded file) as its text. */
function parseBody(text: string): unknown {
  try {
    return JSON.parse(text) as unknown;
  } catch {
    return text;
  }
}

export async function fakeFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const request = input instanceof Request ? input : new Request(input, init);
  const url = new URL(request.url);
  const text = request.method === "GET" || request.method === "HEAD" ? "" : await request.clone().text();
  calls.push({
    method: request.method,
    path: url.pathname,
    body: text ? parseBody(text) : undefined,
    auth: request.headers.get("Authorization"),
  });
  const handler = match(request.method, url.pathname);
  return handler ? handler(request) : json({ error: { code: "not_found", message: "Not found." } }, 404);
}
