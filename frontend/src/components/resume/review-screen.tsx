"use client";

import { useMemo, useState } from "react";

import { Button } from "@/components/button";
import { INPUT, inputBorder } from "@/components/form/controls";
import { label } from "@/lib/format";
import { FIELD_LABELS } from "@/lib/profile/model";
import { NOTE_TEXT, type ConfirmRequest, type ParseItem, type ParseStatus } from "@/lib/resume";

type Decision = "undecided" | "kept" | "removed";
type Row = { item: ParseItem; decision: Decision; value: string };

const GROUPS: { title: string; fields: ParseItem["field"][] }[] = [
  { title: "Experience", fields: ["years", "internship_years", "date_range", "title", "employer"] },
  { title: "Level", fields: ["level"] },
  { title: "Field", fields: ["field"] },
  { title: "Skills", fields: ["skill"] },
  { title: "Education", fields: ["degree", "institution", "graduation_year"] },
];

const FIELD_NAMES: Record<ParseItem["field"], string> = {
  years: "Years of experience",
  internship_years: "Internships (years)",
  date_range: "Dates",
  title: "Job title",
  employer: "Employer",
  level: "Level",
  field: "Field",
  skill: "Skill",
  degree: "Degree",
  institution: "Institution",
  graduation_year: "Graduation year",
};

const LOW_NOTES: Record<string, string> = {
  span_corrected: "We found this at a different place than expected. Check it.",
  not_found: "We couldn’t find this in your resume. Keep it only if it’s right.",
  llm_only: "Only the reading model suggested this. Check it.",
  rules_disagree: "Your title and your years suggest different levels. Check it.",
};

/** How a value reads on screen (the stored value stays as the API gave it). */
export function shownValue(item: ParseItem, value: string): string {
  if (item.field === "level") return label(value);
  if (item.field === "degree") return label(value);
  if (item.field === "field") {
    if (value.startsWith("other:")) return `Other: ${value.slice(6)}`;
    return FIELD_LABELS[value as keyof typeof FIELD_LABELS] ?? value;
  }
  return value;
}

/** The sentence around a span, with the span itself marked. */
function Snippet({ text, start, end }: { text: string; start: number; end: number }) {
  const from = Math.max(0, text.lastIndexOf("\n", start - 1) + 1, start - 80);
  const lineEnd = text.indexOf("\n", end);
  const to = Math.min(lineEnd < 0 ? text.length : lineEnd, end + 80);
  return (
    <p className="mt-1 text-sm text-muted">
      <span className="sr-only">From your resume: </span>“{text.slice(from, start)}
      <mark className="rounded-sm bg-accent-soft px-0.5 text-ink">{text.slice(start, end)}</mark>
      {text.slice(end, to)}”
    </p>
  );
}

export function ReviewScreen({
  status,
  onConfirm,
  saving,
}: {
  status: ParseStatus;
  onConfirm: (body: ConfirmRequest) => void;
  saving: boolean;
}) {
  const result = status.result!;
  const text = status.text ?? "";
  const [rows, setRows] = useState<Row[]>(() =>
    (result.items ?? []).map((item) => ({ item, decision: "undecided", value: item.value })),
  );
  const [added, setAdded] = useState<string[]>([]);
  const [newSkill, setNewSkill] = useState("");
  const [includeInternships, setIncludeInternships] = useState(false);
  const [showHidden, setShowHidden] = useState(false);

  const high = rows.filter((r) => r.item.confidence === "high");
  const low = rows.filter((r) => r.item.confidence === "low");
  const undecided = rows.filter((r) => r.decision === "undecided").length;
  const highUndecided = high.filter((r) => r.decision === "undecided").length;
  const hasInternships = rows.some((r) => r.item.field === "internship_years" && r.decision !== "removed");

  function set(id: string, change: Partial<Row>) {
    setRows((current) => current.map((r) => (r.item.id === id ? { ...r, ...change } : r)));
  }

  function confirmAllHigh() {
    setRows((current) =>
      current.map((r) => (r.item.confidence === "high" && r.decision === "undecided" ? { ...r, decision: "kept" } : r)),
    );
  }

  const grouped = useMemo(
    () =>
      GROUPS.map((group) => ({
        ...group,
        rows: rows.filter((r) => group.fields.includes(r.item.field)),
      })).filter((group) => group.rows.length > 0),
    [rows],
  );

  function submit(event: React.FormEvent) {
    event.preventDefault();
    if (undecided > 0) return;
    onConfirm({
      items: [
        ...rows
          .filter((r) => r.decision === "kept")
          .map((r) => ({ id: r.item.id, field: r.item.field, value: r.value.trim() })),
        ...added.map((value) => ({ id: null, field: "skill" as const, value })),
      ],
      removed: rows.filter((r) => r.decision === "removed").map((r) => r.item.id),
      include_internships: includeInternships,
    });
  }

  return (
    <form noValidate onSubmit={submit} aria-labelledby="review-heading">
      <h2 id="review-heading" className="font-serif text-3xl font-medium">
        Check what we found
      </h2>
      <p className="mt-2 max-w-prose text-[0.9375rem] text-muted">
        Nothing is saved to your profile until you confirm. {high.length} {high.length === 1 ? "field" : "fields"}{" "}
        we’re confident about, {low.length} to check one by one.
      </p>
      {result.notes?.map((note) => (
        <p key={note} className="mt-3 rounded-md border border-rule bg-surface px-4 py-3 text-sm">
          {NOTE_TEXT[note] ?? note}
        </p>
      ))}
      {result.hidden && result.hidden.length > 0 && (
        <div className="mt-3 rounded-md border border-danger/60 bg-danger-bg px-4 py-3 text-sm" role="note">
          <p>
            This file has text you can’t see ({result.hidden.length}{" "}
            {result.hidden.length === 1 ? "place" : "places"}: white, tiny, hidden or off the page). We didn’t use it.{" "}
            <button
              type="button"
              className="font-medium underline"
              aria-expanded={showHidden}
              onClick={() => setShowHidden(!showHidden)}
            >
              {showHidden ? "Hide it" : "Show it"}
            </button>
          </p>
          {showHidden && (
            <ul className="mt-2 list-disc space-y-1 pl-5">
              {result.hidden.map((h, i) => (
                <li key={i}>
                  <span className="font-medium">{h.kind.replace("_", " ")}:</span> {h.text}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {highUndecided > 0 && (
        <div className="mt-6">
          <Button type="button" variant="quiet" onClick={confirmAllHigh}>
            Confirm all {highUndecided} confident {highUndecided === 1 ? "field" : "fields"}
          </Button>
        </div>
      )}

      {grouped.map((group) => (
        <section key={group.title} className="mt-8 border-t border-rule pt-6" aria-label={group.title}>
          <h3 className="font-serif text-xl font-medium">{group.title}</h3>
          <ul className="mt-3 space-y-4">
            {group.rows.map((row) => (
              <ItemRow key={row.item.id} row={row} text={text} set={set} />
            ))}
          </ul>
          {group.title === "Skills" && (
            <div className="mt-4">
              <label htmlFor="add-skill" className="text-sm font-medium">
                Add a skill we missed
              </label>
              <div className="mt-1 flex gap-2">
                <input
                  id="add-skill"
                  value={newSkill}
                  onChange={(e) => setNewSkill(e.target.value)}
                  className={`${INPUT} ${inputBorder()} max-w-xs`}
                />
                <Button
                  type="button"
                  variant="quiet"
                  onClick={() => {
                    const skill = newSkill.trim();
                    if (skill && !added.includes(skill)) setAdded([...added, skill]);
                    setNewSkill("");
                  }}
                >
                  Add
                </Button>
              </div>
              {added.length > 0 && (
                <p className="mt-2 text-sm">
                  Added by you: {added.join(", ")}{" "}
                  <button type="button" className="underline" onClick={() => setAdded([])}>
                    Clear
                  </button>
                </p>
              )}
            </div>
          )}
        </section>
      ))}

      {hasInternships && (
        <label className="mt-8 flex items-start gap-3 text-[0.9375rem]">
          <input
            type="checkbox"
            checked={includeInternships}
            onChange={(e) => setIncludeInternships(e.target.checked)}
            className="mt-1 size-4"
          />
          Count my internships in my years of experience
        </label>
      )}

      <div className="mt-10 flex flex-wrap items-center gap-4 border-t border-rule pt-6">
        <Button type="submit" disabled={undecided > 0 || saving} aria-describedby="save-note">
          {saving ? "Saving…" : "Save to my profile"}
        </Button>
        <p id="save-note" className="text-sm text-muted" aria-live="polite">
          {undecided > 0
            ? `${undecided} ${undecided === 1 ? "field" : "fields"} still to check.`
            : "Every field is checked. Your skills, years and field replace your profile’s, and the level is added to the levels you picked; dealbreakers stay."}
        </p>
      </div>
    </form>
  );
}

function ItemRow({ row, text, set }: { row: Row; text: string; set: (id: string, change: Partial<Row>) => void }) {
  const { item, decision } = row;
  const [editing, setEditing] = useState(false);
  const inputId = `item-${item.id}`;
  const editable = !["level", "field", "degree", "date_range"].includes(item.field);
  const removed = decision === "removed";
  return (
    <li className={`rounded-md border px-4 py-3 ${removed ? "border-rule opacity-60" : "border-rule bg-surface"}`}>
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <div>
          <span className="text-sm text-muted">{FIELD_NAMES[item.field]}</span>{" "}
          {editing ? (
            <input
              id={inputId}
              aria-label={`Edit ${FIELD_NAMES[item.field].toLowerCase()}`}
              value={row.value}
              onChange={(e) => set(item.id, { value: e.target.value })}
              className={`${INPUT} ${inputBorder()} mt-1 max-w-sm`}
            />
          ) : (
            <span className={`font-medium ${removed ? "line-through" : ""}`}>{shownValue(item, row.value)}</span>
          )}
          {item.confidence === "low" && (
            <span className="ml-2 rounded-sm bg-danger-bg px-1.5 py-0.5 text-xs text-danger">Check</span>
          )}
        </div>
        <div className="flex gap-2" role="group" aria-label={`${FIELD_NAMES[item.field]}: ${shownValue(item, row.value)}`}>
          {decision !== "kept" && (
            <button
              type="button"
              className="h-9 rounded-md border border-rule px-3 text-sm hover:border-muted"
              onClick={() => {
                setEditing(false);
                set(item.id, { decision: "kept" });
              }}
            >
              {removed ? "Keep after all" : "Keep"}
            </button>
          )}
          {editable && !removed && (
            <button
              type="button"
              className="h-9 rounded-md border border-rule px-3 text-sm hover:border-muted"
              aria-expanded={editing}
              onClick={() => {
                setEditing(!editing);
                set(item.id, { decision: "kept" });
              }}
            >
              {editing ? "Done" : "Edit"}
            </button>
          )}
          {!removed && (
            <button
              type="button"
              className="h-9 rounded-md border border-rule px-3 text-sm text-danger hover:border-danger"
              onClick={() => {
                setEditing(false);
                set(item.id, { decision: "removed", value: item.value });
              }}
            >
              Remove
            </button>
          )}
        </div>
      </div>
      {item.span && <Snippet text={text} start={item.span.start} end={item.span.end} />}
      {item.confidence === "low" && item.note && (
        <p className="mt-1 text-sm text-danger">{LOW_NOTES[item.note] ?? "Check this field."}</p>
      )}
      {decision === "kept" && !editing && <p className="mt-1 text-sm text-accent">Confirmed.</p>}
    </li>
  );
}
