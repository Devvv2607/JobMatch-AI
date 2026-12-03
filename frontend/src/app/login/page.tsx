import type { Metadata } from "next";

import { AuthForm } from "@/components/auth-form";

export const metadata: Metadata = { title: "Sign in · JobMatch" };

export default async function LoginPage({ searchParams }: { searchParams: Promise<{ deleted?: string }> }) {
  const { deleted } = await searchParams;
  return (
    <AuthForm
      mode="login"
      notice={deleted === "1" ? "Your account and everything in it were deleted. You’re signed out." : undefined}
    />
  );
}
