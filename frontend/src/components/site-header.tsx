"use client";

import Link from "next/link";
import { useState } from "react";

import { useAuthOptional } from "@/lib/auth";

type Page = "matches" | "profile";

const LINKS: { page: Page; href: string; label: string }[] = [
  { page: "matches", href: "/matches", label: "Matches" },
  { page: "profile", href: "/profile", label: "Profile" },
];

/**
 * The skip link and the one top bar every screen uses: JobMatch · Matches · Profile, and
 * on the right the account (email and Sign out) when signed in, or Sign in.
 */
export function SiteHeader({ current, skipLabel }: { current?: Page; skipLabel: string }) {
  return (
    <>
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-10 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2"
      >
        {skipLabel}
      </a>
      <header className="border-b border-rule">
        <div className="mx-auto flex h-14 w-full max-w-4xl items-center justify-between gap-4 px-4 sm:px-6">
          <div className="flex min-w-0 items-center gap-6">
            <Link href="/" className="font-serif text-lg">
              JobMatch
            </Link>
            <nav aria-label="Main">
              <ul className="flex gap-5 text-sm">
                {LINKS.map((link) => (
                  <li key={link.page}>
                    <Link
                      href={link.href}
                      aria-current={current === link.page ? "page" : undefined}
                      className={`inline-flex min-h-11 items-center underline-offset-[6px] ${
                        current === link.page ? "underline decoration-accent decoration-2" : "hover:underline"
                      }`}
                    >
                      {link.label}
                    </Link>
                  </li>
                ))}
              </ul>
            </nav>
          </div>
          <Account />
        </div>
      </header>
    </>
  );
}

function Account() {
  const auth = useAuthOptional();
  const [signingOut, setSigningOut] = useState(false);
  if (!auth || auth.state.status === "loading") return <span aria-hidden="true" className="min-h-11" />;
  if (auth.state.status === "signed-out")
    return (
      <Link href="/login" className="inline-flex min-h-11 items-center text-sm hover:underline">
        Sign in
      </Link>
    );
  const { logout } = auth;
  return (
    <div className="flex min-w-0 items-center gap-4">
      <span className="hidden truncate text-sm text-muted sm:inline" title={auth.state.user.email}>
        {auth.state.user.email}
      </span>
      <button
        type="button"
        onClick={async () => {
          setSigningOut(true);
          try {
            await logout();
          } finally {
            setSigningOut(false);
          }
        }}
        disabled={signingOut}
        className="inline-flex min-h-11 shrink-0 items-center text-sm text-accent underline decoration-rule underline-offset-4 hover:decoration-accent disabled:opacity-60"
      >
        {signingOut ? "Signing out…" : "Sign out"}
      </button>
    </div>
  );
}
