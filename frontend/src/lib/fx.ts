"use client";

import { useEffect, useState } from "react";

import { api } from "./api";
import type { components } from "./api-types";

/**
 * Exchange rates come from the backend (GET /api/v1/fx): the dated table it converts
 * every salary with, posting salaries and the `min_salary` dealbreaker alike. The browser
 * keeps no rate of its own; it only uses one for the "≈ $8,517/yr" hint.
 */
export type FxRates = components["schemas"]["FxRates"];

let request: Promise<FxRates | null> | null = null;
let loaded: FxRates | null = null;

export function loadFxRates(): Promise<FxRates | null> {
  request ??= api
    .GET("/api/v1/fx")
    .then(({ data }) => data ?? null)
    .catch(() => null)
    .then((rates) => {
      if (!rates) request = null; // try again next time
      else loaded = rates;
      return rates;
    });
  return request;
}

/**
 * Whether the backend's rate table has this currency: null until the table has loaded
 * (then nothing is claimed either way).
 */
export function knownCurrency(code: string): boolean | null {
  return loaded ? code in loaded.usd_per_unit : null;
}

/** For tests: forget the loaded table. */
export function resetFxRates() {
  request = null;
  loaded = null;
}

/** The rate table, or null until it has loaded (or if the API can't be reached). */
export function useFxRates(): FxRates | null {
  const [rates, setRates] = useState<FxRates | null>(null);
  useEffect(() => {
    let live = true;
    void loadFxRates().then((r) => {
      if (live) setRates(r);
    });
    return () => {
      live = false;
    };
  }, []);
  return rates;
}

/** "≈ $8,517/yr" */
export function usdHint(usd: number): string {
  return `≈ $${usd.toLocaleString("en-US")}/yr`;
}

const RATE_DATE = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric" });

/** "16 Nov 2026" */
export function rateDate(rates: FxRates): string {
  return RATE_DATE.format(new Date(`${rates.as_of}T00:00:00Z`));
}
