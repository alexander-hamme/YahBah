"use client";

import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { ApiErrorMessage } from "@/components/api-error-message";
import { DATA_TYPES, FIELD, LABEL, RADIO, SENSITIVITIES } from "@/components/fact-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { deleteFact, saveFact, updateFact } from "@/lib/api";
import { factsKey, useActiveUser } from "@/lib/queries";
import { asApiError, toast } from "@/lib/toast";
import type { FactDataType, FactRecord, FactSensitivity, FactUpdate, FactValue } from "@/lib/types";

// One `facts:` item of the active user's personal.yaml, edited in place (PUT /facts/{id}), added (POST /facts) or
// deleted. The server owns every rule about ids, values and placeholders; the client only waits until
// the required parts were typed.

/** The editor's state: every control's text as typed. `text` holds non-boolean values (a list one per line). */
export interface FactEditorDraft {
  id: string;
  kind: string;
  dataType: FactDataType;
  text: string;
  bool: boolean | null;
  description: string;
  jurisdiction: string;
  sensitivity: FactSensitivity;
  guidance: string;
  aliases: string;
  examples: string;
  appliesTo: string;
}

export function editorDraft(fact: FactRecord | null): FactEditorDraft {
  if (!fact) {
    return {
      id: "",
      kind: "",
      dataType: "text",
      text: "",
      bool: null,
      description: "",
      jurisdiction: "",
      sensitivity: "normal",
      guidance: "",
      aliases: "",
      examples: "",
      appliesTo: "",
    };
  }
  const v = fact.value;
  return {
    id: fact.id,
    kind: fact.kind,
    dataType: fact.data_type,
    text: Array.isArray(v) ? v.join("\n") : typeof v === "boolean" ? "" : String(v),
    bool: typeof v === "boolean" ? v : null,
    description: fact.description,
    jurisdiction: fact.jurisdiction ?? "",
    sensitivity: fact.sensitivity,
    guidance: fact.guidance,
    aliases: fact.aliases.join("\n"),
    examples: fact.examples.join("\n"),
    appliesTo: fact.applies_to,
  };
}

/** Non-blank lines, trimmed. */
function lines(text: string): string[] {
  return text
    .split("\n")
    .map((l) => l.trim())
    .filter(Boolean);
}

/** The PUT /facts/{id} body, or null while id, kind, description or the value is still blank. */
export function toFactUpdate(d: FactEditorDraft): FactUpdate | null {
  const id = d.id.trim();
  const kind = d.kind.trim();
  const description = d.description.trim();
  if (!id || !kind || !description) return null;
  let value: FactValue;
  if (d.dataType === "boolean") {
    if (d.bool === null) return null;
    value = d.bool;
  } else if (d.dataType === "list") {
    value = lines(d.text);
    if (value.length === 0) return null;
  } else {
    const text = d.text.trim();
    if (!text) return null;
    // Not a number: send the text, so the server's invalid_fact names the problem.
    value = d.dataType === "number" && !Number.isNaN(Number(text)) ? Number(text) : text;
  }
  return {
    id,
    kind,
    data_type: d.dataType,
    value,
    description,
    aliases: lines(d.aliases),
    examples: lines(d.examples),
    guidance: d.guidance.trim(),
    jurisdiction: d.jurisdiction.trim() || null,
    applies_to: d.appliesTo.trim(),
    sensitivity: d.sensitivity,
  };
}

const INPUT = "border-white/10 bg-white/5";

/** Edit `fact`, or add a new one when it's null. `onDone` closes the editor. */
export function FactEditor({ fact, onDone }: { fact: FactRecord | null; onDone: () => void }) {
  const uid = useId();
  const queryClient = useQueryClient();
  const userId = useActiveUser()?.id;
  const [draft, setDraft] = useState(() => editorDraft(fact));
  const [confirmDelete, setConfirmDelete] = useState(false);
  const set = <K extends keyof FactEditorDraft>(key: K, value: FactEditorDraft[K]) =>
    setDraft((d) => ({ ...d, [key]: value }));

  // The list refreshes before the editor closes, so the row never shows the old value meanwhile.
  // onMutate pins the user whose list was on screen: theirs is the one that changed.
  const save = useMutation({
    mutationFn: (body: FactUpdate) => (fact ? updateFact(fact.id, body) : saveFact({ ...body, replaces: null })),
    meta: { inlineErrors: true },
    onMutate: () => ({ userId }),
    onSuccess: async (_saved, body, { userId: owner }) => {
      if (owner) await queryClient.invalidateQueries({ queryKey: factsKey(owner) });
      toast.success(fact ? "Fact updated" : "Fact added", body.id);
      onDone();
    },
  });
  const remove = useMutation({
    mutationFn: deleteFact,
    meta: { inlineErrors: true },
    onMutate: () => ({ userId }),
    onSuccess: async (_none, id, { userId: owner }) => {
      if (owner) await queryClient.invalidateQueries({ queryKey: factsKey(owner) });
      toast.success("Fact deleted", id);
      onDone();
    },
  });

  const body = toFactUpdate(draft);
  const pending = save.isPending || remove.isPending;
  const error = save.isError ? asApiError(save.error) : remove.isError ? asApiError(remove.error) : null;
  const valueId = `${uid}-value`;

  let valueControl: React.ReactNode;
  if (draft.dataType === "boolean") {
    valueControl = (
      <fieldset className="space-y-1">
        <legend className={LABEL}>Value</legend>
        <div className="flex gap-4 pt-1">
          {([true, false] as const).map((v) => (
            <label key={String(v)} className="inline-flex items-center gap-1.5 text-sm text-foreground">
              <input
                type="radio"
                name={valueId}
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
  } else {
    const onChange = (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => set("text", e.target.value);
    valueControl = (
      <div className="space-y-1">
        <label htmlFor={valueId} className={LABEL}>
          Value
        </label>
        {draft.dataType === "date" ? (
          <input id={valueId} type="date" value={draft.text} onChange={onChange} className={`${FIELD} max-w-48`} />
        ) : draft.dataType === "number" ? (
          <Input
            id={valueId}
            inputMode="decimal"
            value={draft.text}
            onChange={onChange}
            className={`${INPUT} max-w-48`}
          />
        ) : draft.dataType === "list" ? (
          <>
            <textarea
              id={valueId}
              value={draft.text}
              rows={4}
              onChange={onChange}
              aria-describedby={`${valueId}-hint`}
              className={FIELD}
            />
            <p id={`${valueId}-hint`} className="text-xs text-muted-foreground">
              One per line
            </p>
          </>
        ) : (
          <textarea id={valueId} value={draft.text} rows={2} maxLength={2000} onChange={onChange} className={FIELD} />
        )}
      </div>
    );
  }

  return (
    <form
      aria-label={fact ? `Edit fact ${fact.id}` : "New fact"}
      onSubmit={(e) => {
        e.preventDefault();
        if (body) save.mutate(body);
      }}
      className="space-y-3 rounded-lg border border-cyan-500/20 bg-black/30 p-3 text-sm"
    >
      <fieldset disabled={pending} className="grid gap-3 sm:grid-cols-2">
        <div className="space-y-1">
          <label htmlFor={`${uid}-id`} className={LABEL}>
            Id
          </label>
          <Input
            id={`${uid}-id`}
            value={draft.id}
            onChange={(e) => set("id", e.target.value)}
            aria-describedby={fact ? `${uid}-id-hint` : undefined}
            className={`${INPUT} font-mono`}
          />
          {fact && (
            <p id={`${uid}-id-hint`} className="text-xs text-muted-foreground">
              Renaming keeps the fact in place
            </p>
          )}
        </div>
        <div className="space-y-1">
          <label htmlFor={`${uid}-kind`} className={LABEL}>
            Kind
          </label>
          <Input
            id={`${uid}-kind`}
            value={draft.kind}
            onChange={(e) => set("kind", e.target.value)}
            className={`${INPUT} font-mono`}
          />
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
            {DATA_TYPES.map((t) => (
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
        <div className="sm:col-span-2">{valueControl}</div>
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
            className={`${INPUT} max-w-20 font-mono`}
          />
          <p id={`${uid}-jurisdiction-hint`} className="text-xs text-muted-foreground">
            Country code (CA, DE) or EU; blank if it applies everywhere.
          </p>
        </div>
        <div className="space-y-1">
          <label htmlFor={`${uid}-applies-to`} className={LABEL}>
            Applies to
          </label>
          <Input
            id={`${uid}-applies-to`}
            value={draft.appliesTo}
            onChange={(e) => set("appliesTo", e.target.value)}
            maxLength={300}
            className={INPUT}
          />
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
        <div className="space-y-1">
          <label htmlFor={`${uid}-aliases`} className={LABEL}>
            Aliases
          </label>
          <textarea
            id={`${uid}-aliases`}
            value={draft.aliases}
            onChange={(e) => set("aliases", e.target.value)}
            rows={3}
            aria-describedby={`${uid}-aliases-hint`}
            className={FIELD}
          />
          <p id={`${uid}-aliases-hint`} className="text-xs text-muted-foreground">
            Other ways forms ask for it, one per line
          </p>
        </div>
        <div className="space-y-1">
          <label htmlFor={`${uid}-examples`} className={LABEL}>
            Examples
          </label>
          <textarea
            id={`${uid}-examples`}
            value={draft.examples}
            onChange={(e) => set("examples", e.target.value)}
            rows={3}
            aria-describedby={`${uid}-examples-hint`}
            className={FIELD}
          />
          <p id={`${uid}-examples-hint`} className="text-xs text-muted-foreground">
            Example questions it answers, one per line
          </p>
        </div>
      </fieldset>

      {error && <ApiErrorMessage title={remove.isError ? "Couldn't delete this fact" : "Couldn't save this fact"} error={error} />}

      {confirmDelete && fact ? (
        <div role="group" aria-label="Confirm delete" className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <p className="text-sm text-red-200">
            Delete <code className="font-mono">{fact.id}</code> from your personal.yaml? New runs won&apos;t know it.
          </p>
          <Button
            type="button"
            variant="destructive"
            size="sm"
            disabled={pending}
            onClick={() => {
              save.reset();
              remove.mutate(fact.id);
            }}
          >
            {remove.isPending && <Loader2 className="animate-spin" aria-hidden />}
            Yes, delete
          </Button>
          <Button type="button" variant="ghost" size="sm" disabled={pending} onClick={() => setConfirmDelete(false)}>
            Never mind
          </Button>
        </div>
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="submit"
            size="sm"
            disabled={!body || pending}
            onClick={() => remove.reset()}
          >
            {save.isPending && <Loader2 className="animate-spin" aria-hidden />}
            {fact ? "Save fact" : "Add fact"}
          </Button>
          <Button type="button" variant="ghost" size="sm" disabled={pending} onClick={onDone}>
            Cancel
          </Button>
          {fact && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={pending}
              onClick={() => setConfirmDelete(true)}
              className="ml-auto text-red-300 hover:text-red-200"
            >
              Delete
            </Button>
          )}
        </div>
      )}
    </form>
  );
}
