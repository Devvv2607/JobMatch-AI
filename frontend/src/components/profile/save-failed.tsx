import type { ApiError } from "@/lib/api";

/** Why a profile save failed: the browser refused (`error` null), or the account's API did. */
export function SaveFailed({ error, className = "" }: { error: ApiError | null; className?: string }) {
  return (
    <div role="alert" className={`rounded-md border border-danger/40 bg-danger-bg px-4 py-3 text-sm ${className}`}>
      {error === null ? (
        <>
          <p className="font-medium">Your browser didn’t let us save your profile.</p>
          <p className="mt-1">
            It may be in private mode or out of space. Your answers are still here; try again, or allow this site to
            store data.
          </p>
        </>
      ) : (
        <>
          <p className="font-medium">We couldn’t save your profile to your account.</p>
          <p className="mt-1">
            {error.message} Your answers are still here; try again.
          </p>
        </>
      )}
    </div>
  );
}
