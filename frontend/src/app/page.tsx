"use client";

import { useRouter } from "next/navigation";
import { useEffect } from "react";

import { useAuth } from "@/lib/auth";
import { useStoredProfile } from "@/lib/profile/store";

/**
 * "/" has no page of its own. Signed in: to today's matches when there is a profile,
 * else to onboarding (and to the profile page if the profile can't be read, which says
 * why). Signed out: to sign-in.
 */
export default function Home() {
  const { state } = useAuth();
  const profile = useStoredProfile();
  const router = useRouter();

  useEffect(() => {
    if (state.status === "signed-out") router.replace("/login");
    if (state.status !== "signed-in" || profile === null) return;
    if (profile.status === "ready") router.replace("/matches");
    else if (profile.status === "empty") router.replace("/onboarding");
    else router.replace("/profile");
  }, [state.status, profile, router]);

  return (
    <main className="flex min-h-dvh items-center justify-center px-4" aria-busy="true">
      <p className="text-muted" role="status">
        Loading…
      </p>
    </main>
  );
}
