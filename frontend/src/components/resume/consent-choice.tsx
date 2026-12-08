"use client";

import { GROQ_PRIVACY_URL, LOCAL_UNAVAILABLE, type ParseProvider } from "@/lib/resume";

/** Where a resume is read (docs/briefs/phase-5c.md §4). No default: nothing is chosen
 * until the user picks one, and the upload waits for it. */
export function ConsentChoice({
  value,
  onChange,
  legend = "How should we read your resume?",
  localAvailable,
}: {
  value: ParseProvider | null;
  onChange: (value: ParseProvider) => void;
  legend?: string;
  /** False: no local model runs here, so the option is shown but can't be chosen. */
  localAvailable: boolean;
}) {
  return (
    <fieldset className="flex flex-col gap-3">
      <legend className="mb-1 text-[0.9375rem] font-medium">{legend}</legend>
      <Option
        id="parse-groq"
        checked={value === "groq"}
        onSelect={() => onChange("groq")}
        title="Read it with Groq (fast)"
      >
        Sent to Groq only to read it, with your name and contact details hidden.{" "}
        <a href={GROQ_PRIVACY_URL} target="_blank" rel="noreferrer" className="text-accent underline">
          Groq’s privacy policy
        </a>
      </Option>
      <Option
        id="parse-local"
        checked={localAvailable && value === "local"}
        onSelect={() => onChange("local")}
        title="Read it on this server only (slower)"
        disabled={!localAvailable}
      >
        {localAvailable ? "Nothing leaves this server. Takes a minute or two." : LOCAL_UNAVAILABLE}
      </Option>
    </fieldset>
  );
}

function Option({
  id,
  checked,
  onSelect,
  title,
  disabled = false,
  children,
}: {
  id: string;
  checked: boolean;
  onSelect: () => void;
  title: string;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <div
      className={`flex items-start gap-3 rounded-md border px-4 py-3 ${checked ? "border-accent" : "border-rule"} ${disabled ? "opacity-70" : ""}`}
    >
      <input
        id={id}
        type="radio"
        name="parse-provider"
        checked={checked}
        onChange={onSelect}
        disabled={disabled}
        aria-describedby={`${id}-note`}
        className="mt-1 size-4 accent-[var(--color-accent)]"
      />
      <div>
        <label htmlFor={id} className="text-[0.9375rem] font-medium">
          {title}
        </label>
        <p id={`${id}-note`} className="text-sm text-muted">
          {children}
        </p>
      </div>
    </div>
  );
}
