"use client";

import { AccountSync } from "@/components/account-sync";
import { setMode } from "@/lib/account/mode";
import { AuthProvider } from "@/lib/auth";

// Until the session is restored, read neither this browser's profile nor the account's,
// so a signed-in user never sees the browser's copy first (lib/account/mode.ts).
if (typeof window !== "undefined") setMode({ kind: "pending" });

export function Providers({ children }: { children: React.ReactNode }) {
  return (
    <AuthProvider>
      <AccountSync />
      {children}
    </AuthProvider>
  );
}
