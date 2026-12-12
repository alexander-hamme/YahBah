"use client";

import { useId, useState } from "react";
import Link from "next/link";
import { useMutation } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { ApiErrorMessage } from "@/components/api-error-message";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { saveFact } from "@/lib/api";
import { asApiError } from "@/lib/toast";
import type { FactDataType, FactSensitivity, NewFact, SavedFact, UnresolvedQuestion } from "@/lib/types";

// One unanswered question as a fact form. The answer lives in this component's state only: it goes
// to POST /facts and nowhere else (no toast, parent state, query cache or URL). The server owns every
// rule about ids, values and placeholders; the client only waits until something was typed.

/** The control the answer gets. */
export type AnswerInput = "boolean" | "choice" | "date" | "number" | "text";

/** The form's state. `text` holds every non-boolean answer; `bool` the boolean one. */
export interface FactDraft {
  id: string;
  kind: string;
  dataType: FactDataType;
  description: string;
  jurisdiction: string;
  sensitivity: FactSensitivity;
  guidance: string;
  text: string;
  bool: boolean | null;
  replaces: string;
}

/** A fact id from a label: the same rule as `_fact_template` in llm/answers.py. */
export function factSlug(label: string): string {
  const slug =
    label
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "")
      .slice(0, 40)
      .replace(/_+$/, "") || "fact";
  return /^\d/.test(slug) ? `f_${slug}` : slug;
}

const YES_NO_LABEL = /^(do|are|have|will|can|did|is) you\b|^please confirm\b/i;

function isYesNo(options: readonly string[]): boolean {
  if (options.length !== 2) return false;
  const lower = new Set(options.map((o) => o.trim().toLowerCase()));
  return lower.has("yes") && lower.has("no");
}

export function answerInput(q: Pick<UnresolvedQuestion, "label" | "type" | "options">): AnswerInput {
  const options = q.options;
  if (isYesNo(options)) return "boolean";
  // A lone checkbox is yes/no; a checkbox group with several options is a choice.
  if (q.type === "checkbox" && options.length < 2) return "boolean";
  if (options.length === 0 && YES_NO_LABEL.test(q.label.trim())) return "boolean";
  if (options.length >= 2 && options.length <= 12) return "choice";
  if (q.type === "date") return "date";
  if (q.type === "number") return "number";
  return "text";
}

const TEMPLATE_ID = /^- id: '?([a-z][a-z0-9_]*)'?$/m;
const TEMPLATE_KIND = /^ {2}kind: '?([a-z][a-z0-9_]*)'?$/m;
const TEMPLATE_JURISDICTION = /^ {2}jurisdiction: '?([A-Z]{2}|EU)'?$/m;
const LEGAL_HINT = /work_auth|right_to_work|visa|sponsor/;

export function draftFromQuestion(q: UnresolvedQuestion): FactDraft {
  const id = q.fact_template.match(TEMPLATE_ID)?.[1] ?? factSlug(q.label);
  const kind = q.fact_template.match(TEMPLATE_KIND)?.[1] ?? id;
  const input = answerInput(q);
  return {
    id,
    kind,
    dataType: input === "boolean" || input === "date" || input === "number" ? input : "text",
    description: q.requested_info || q.label,
    jurisdiction: q.fact_template.match(TEMPLATE_JURISDICTION)?.[1] ?? "",
    sensitivity: LEGAL_HINT.test(id) || LEGAL_HINT.test(kind) ? "legal" : "normal",
    guidance: "",
    text: "",
    bool: null,
    replaces: "",
  };
}

/** The POST /facts body, or null while something required is still blank. */
export function toNewFact(d: FactDraft): NewFact | null {
  const id = d.id.trim();
  const kind = d.kind.trim();
  const description = d.description.trim();
  if (!id || !kind || !description) return null;
  let value: string | boolean;
  if (d.dataType === "boolean") {
    if (d.bool === null) return null;
    value = d.bool;
  } else {
    value = d.text.trim();
    if (!value) return null;
  }
  return {
    id,
    kind,
    data_type: d.dataType,
    value,
    description,
    aliases: [],
    examples: [],
    guidance: d.guidance.trim(),
    jurisdiction: d.jurisdiction.trim() || null,
    applies_to: "",
    sensitivity: d.sensitivity,
    replaces: d.replaces || null,
  };
}

export const DATA_TYPES: { value: FactDataType; label: string }[] = [
  { value: "text", label: "Text" },
  { value: "boolean", label: "Yes / no" },
  { value: "number", label: "Number" },
  { value: "date", label: "Date" },
  { value: "relative_availability", label: "Availability" },
  { value: "list", label: "List" },
];

export const SENSITIVITIES: { value: FactSensitivity; label: string }[] = [
  { value: "normal", label: "Normal" },
  { value: "legal", label: "Legal (work authorization, visas)" },
  { value: "eeo", label: "EEO (equal-opportunity questions)" },
];

export const FIELD =
  "w-full rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-sm text-foreground focus:border-cyan-500/40 focus:outline-none focus-visible:ring-2 focus-visible:ring-cyan-500/30";
export const LABEL = "block text-xs font-medium text-foreground/80";
export const RADIO = "h-3.5 w-3.5 accent-cyan-400";

/** Radios for up to 6 options, a native select above that. */
function ChoiceAnswer({
  name,
  options,
  value,
  onChange,
  describedBy,
}: {
  name: string;
  options: readonly string[];
  value: string;
  onChange: (value: string) => void;
  describedBy?: string;
}) {
  if (options.length > 6) {
    return (
      <div className="space-y-1">
        <label htmlFor={name} className={LABEL}>
          Your answer
        </label>
        <select
          id={name}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          aria-describedby={describedBy}
          className={FIELD}
        >
          <option value="">Choose one</option>
          {options.map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </select>
      </div>
    );
  }
  return (
    <fieldset aria-describedby={describedBy} className="space-y-1">
      <legend className={LABEL}>Your answer</legend>
      <div className="flex flex-wrap gap-x-4 gap-y-1.5 pt-1">
        {options.map((o) => (
          <label key={o} className="inline-flex items-center gap-1.5 text-sm text-foreground">
            <input
              type="radio"
              name={name}
              value={o}
              checked={value === o}
              onChange={() => onChange(o)}
              className={RADIO}
            />
            {o}
          </label>
        ))}
      </div>
    </fieldset>
  );
}

/**
 * Answer one question and save it to the active user's personal.yaml as a verified fact. `replaceable`: YAML
 * fact ids the answer may replace (an `unsupported` row's conflicting facts); `profileFields`: profile
 * fields the engine also looked at, which the Profile page edits.
 */
export function FactForm({
  question,
  replaceable,
  profileFields,
  savedId,
  onSaved,
}: {
  question: UnresolvedQuestion;
  replaceable: readonly string[];
  profileFields: readonly string[];
  /** Set once this form's answer is saved: a further save then replaces that fact in place. */
  savedId?: string;
  onSaved: (saved: SavedFact) => void;
}) {
  const uid = useId();
  const [draft, setDraft] = useState(() => draftFromQuestion(question));
  const set = <K extends keyof FactDraft>(key: K, value: FactDraft[K]) => setDraft((d) => ({ ...d, [key]: value }));

  const mutation = useMutation({
    mutationFn: saveFact,
    meta: { inlineErrors: true },
    onSuccess: onSaved,
  });

  const fact = toNewFact(draft);
  const error = mutation.isError ? asApiError(mutation.error) : null;
  // Replace resends what's in the form now, so an edit made after the 409 isn't lost.
  const replaceId = !savedId && error?.code === "fact_exists" && fact && fact.id === mutation.variables?.id ? fact.id : null;
  const input = answerInput(question);
  const helpId = question.requested_info ? `${uid}-help` : undefined;
  const answerId = `${uid}-answer`;

  let answer: React.ReactNode;
  if (draft.dataType === "boolean") {
    answer = (
      <fieldset aria-describedby={helpId} className="space-y-1">
        <legend className={LABEL}>Your answer</legend>
        <div className="flex gap-4 pt-1">
          {([true, false] as const).map((v) => (
            <label key={String(v)} className="inline-flex items-center gap-1.5 text-sm text-foreground">
              <input
                type="radio"
                name={answerId}
                checked={draft.bool === v}
                onChange={() => set("bool", v)}
                className={RADIO}
              />
              {v ? "Yes" : "No"}
            </label>
          ))}
        </div>
      </fieldset>
    );
  } else if (input === "choice" && draft.dataType === "text") {
    answer = (
      <ChoiceAnswer
        name={answerId}
        options={question.options}
        value={draft.text}
        onChange={(v) => set("text", v)}
        describedBy={helpId}
      />
    );
  } else {
    const common = {
      id: answerId,
      value: draft.text,
      "aria-describedby": helpId,
    };
    answer = (
      <div className="space-y-1">
        <label htmlFor={answerId} className={LABEL}>
          Your answer
        </label>
        {draft.dataType === "date" ? (
          <input {...common} type="date" onChange={(e) => set("text", e.target.value)} className={FIELD} />
        ) : draft.dataType === "number" ? (
          <Input
            {...common}
            inputMode="decimal"
            onChange={(e) => set("text", e.target.value)}
            className="max-w-48 border-white/10 bg-white/5"
          />
        ) : (
          <textarea {...common} rows={2} onChange={(e) => set("text", e.target.value)} className={FIELD} />
        )}
      </div>
    );
  }

  return (
    <form
      aria-label={`Answer: ${question.label}`}
      onSubmit={(e) => {
        e.preventDefault();
        if (fact) mutation.mutate(savedId ? { ...fact, replaces: savedId } : fact);
      }}
      className="space-y-3 rounded-lg border border-white/10 bg-black/20 p-3"
    >
      {answer}
      {helpId && (
        <p id={helpId} className="text-xs text-muted-foreground">
          What to give: {question.requested_info}
        </p>
      )}

      {replaceable.length > 0 && !savedId && (
        <div className="space-y-1">
          <label htmlFor={`${uid}-replaces`} className={LABEL}>
            Replaces
          </label>
          <select
            id={`${uid}-replaces`}
            value={draft.replaces}
            onChange={(e) => set("replaces", e.target.value)}
            className={`${FIELD} max-w-xs`}
          >
            <option value="">Nothing (add a new fact)</option>
            {replaceable.map((id) => (
              <option key={id} value={id}>
                {id}
              </option>
            ))}
          </select>
        </div>
      )}

      {profileFields.length > 0 && (
        <p className="text-xs text-muted-foreground">
          It also looked at your profile&apos;s {profileFields.join(", ")}; edit them on the{" "}
          <Link href="/profile" className="text-cyan-300 underline-offset-2 hover:underline">
            Profile page
          </Link>{" "}
          if that&apos;s out of date.
        </p>
      )}

      <details className="group text-sm">
        <summary className="cursor-pointer select-none text-xs font-medium text-muted-foreground hover:text-foreground">
          Fact details
        </summary>
        <div className="mt-2 grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor={`${uid}-id`} className={LABEL}>
              Id
            </label>
            <Input
              id={`${uid}-id`}
              value={draft.id}
              onChange={(e) => set("id", e.target.value)}
              className="border-white/10 bg-white/5 font-mono"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor={`${uid}-kind`} className={LABEL}>
              Kind
            </label>
            <Input
              id={`${uid}-kind`}
              value={draft.kind}
              onChange={(e) => set("kind", e.target.value)}
              className="border-white/10 bg-white/5 font-mono"
            />
          </div>
          <div className="space-y-1 sm:col-span-2">
            <label htmlFor={`${uid}-description`} className={LABEL}>
              Description
            </label>
            <textarea
              id={`${uid}-description`}
              value={draft.description}
              onChange={(e) => set("description", e.target.value.replace(/[\r\n\t]+/g, " "))}
              rows={2}
              maxLength={300}
              className={FIELD}
            />
          </div>
          <div className="space-y-1">
            <label htmlFor={`${uid}-jurisdiction`} className={LABEL}>
              Jurisdiction
            </label>
            <Input
              id={`${uid}-jurisdiction`}
              value={draft.jurisdiction}
              onChange={(e) => set("jurisdiction", e.target.value.toUpperCase())}
              maxLength={2}
              aria-describedby={`${uid}-jurisdiction-hint`}
              className="max-w-20 border-white/10 bg-white/5 font-mono"
            />
            <p id={`${uid}-jurisdiction-hint`} className="text-xs text-muted-foreground">
              Country code (CA, DE) or EU; blank if it applies everywhere.
            </p>
          </div>
          <div className="space-y-1">
            <label htmlFor={`${uid}-type`} className={LABEL}>
              Type
            </label>
            <select
              id={`${uid}-type`}
              value={draft.dataType}
              onChange={(e) => set("dataType", e.target.value as FactDataType)}
              className={FIELD}
            >
              {DATA_TYPES.filter((t) => t.value !== "list").map((t) => (
                <option key={t.value} value={t.value}>
                  {t.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1">
            <label htmlFor={`${uid}-sensitivity`} className={LABEL}>
              Sensitivity
            </label>
            <select
              id={`${uid}-sensitivity`}
              value={draft.sensitivity}
              onChange={(e) => set("sensitivity", e.target.value as FactSensitivity)}
              className={FIELD}
            >
              {SENSITIVITIES.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </select>
          </div>
          <div className="space-y-1 sm:col-span-2">
            <label htmlFor={`${uid}-guidance`} className={LABEL}>
              Guidance
            </label>
            <textarea
              id={`${uid}-guidance`}
              value={draft.guidance}
              onChange={(e) => set("guidance", e.target.value)}
              rows={2}
              maxLength={300}
              aria-describedby={`${uid}-guidance-hint`}
              className={FIELD}
            />
            <p id={`${uid}-guidance-hint`} className="text-xs text-muted-foreground">
              What this fact does NOT imply
            </p>
          </div>
        </div>
      </details>

      {error && (
        <div className="space-y-2">
          <ApiErrorMessage title="Couldn't save this fact" error={error} />
          {replaceId && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={mutation.isPending}
              onClick={() => fact && mutation.mutate({ ...fact, replaces: replaceId })}
            >
              Replace {replaceId}
            </Button>
          )}
        </div>
      )}

      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Button type="submit" size="sm" disabled={!fact || mutation.isPending}>
          {mutation.isPending && <Loader2 className="animate-spin" aria-hidden />}
          Save fact
        </Button>
        <p className="text-xs text-muted-foreground">
          Saved as a verified fact in your personal.yaml; new runs use it.
        </p>
      </div>
    </form>
  );
}
