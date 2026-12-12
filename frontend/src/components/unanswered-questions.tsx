"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, RotateCw } from "lucide-react";
import { ApiErrorMessage } from "@/components/api-error-message";
import { FactForm } from "@/components/fact-form";
import { retryStarted, useRetryPrompt } from "@/components/run-actions";
import { Button } from "@/components/ui/button";
import { artifactDownloadUrl, retryRun } from "@/lib/api";
import { useQuery } from "@/lib/queries";
import { asApiError } from "@/lib/toast";
import type { Artifact, SavedFact, UnresolvedQuestion, UnresolvedStatus } from "@/lib/types";
import { cn } from "@/lib/utils";

// The blocking questions of a `needs_answer` run, read from its newest `answer_plan` artifact (fact
// ids and templates, never fact values). The user answers each one here: POST /facts saves it to
// the active user's personal.yaml as a verified fact straight away, and a retry starts a new run that reads it.
// Answers stay inside each row's form; this panel only learns the saved fact's id.

const STATUS_LABEL: Record<UnresolvedStatus, string> = {
  missing_fact: "No stored fact",
  needs_clarification: "Unclear question",
  unsupported: "Couldn't be backed by your facts",
  invalid_value: "No valid answer for this field",
};

/** The newest `answer_plan`: a later answering pass (fill, new fields) supersedes the first one. */
export function latestAnswerPlan(artifacts: readonly Artifact[]): Artifact | undefined {
  return artifacts
    .filter((a) => a.artifact_type === "answer_plan")
    .reduce<Artifact | undefined>((best, a) => (!best || a.created_at >= best.created_at ? a : best), undefined);
}

const text = (v: unknown): string => (typeof v === "string" ? v : "");
const strings = (v: unknown): string[] => (Array.isArray(v) ? v.filter((x): x is string => typeof x === "string") : []);

/** What the panel reads from an `answer_plan`: its questions, and the fact ids each field's answer looked at. */
interface ParsedAnswerPlan {
  questions: UnresolvedQuestion[];
  factIds: Record<string, string[]>;
}

function parseAnswerPlan(data: unknown): ParsedAnswerPlan {
  const plan = data as { unresolved?: unknown; fields?: unknown } | null;
  const rows = plan?.unresolved;
  if (!Array.isArray(rows)) throw new Error("answer_plan has no unresolved list");
  const questions = rows.map((raw: Record<string, unknown>, i) => ({
    key: text(raw.key) || String(i),
    label: text(raw.label) || text(raw.key) || `Question ${i + 1}`,
    type: text(raw.type),
    required: raw.required === true,
    status: text(raw.status) as UnresolvedStatus,
    reason: text(raw.reason),
    requested_info: text(raw.requested_info),
    fact_template: text(raw.fact_template),
    options: strings(raw.options),
  }));
  const factIds: Record<string, string[]> = {};
  const fields: unknown = plan?.fields;
  if (Array.isArray(fields)) {
    for (const row of fields) {
      if (row && typeof row === "object" && "key" in row && typeof row.key === "string" && row.key) {
        factIds[row.key] = strings("fact_ids" in row ? row.fact_ids : undefined);
      }
    }
  }
  return { questions, factIds };
}

const HEADING_ID = "unanswered-questions";

function Panel({ children, busy = false }: { children: React.ReactNode; busy?: boolean }) {
  return (
    <section aria-labelledby={HEADING_ID} aria-busy={busy} className="glass-panel rounded-xl px-5 pb-5 pt-4 space-y-3">
      <h3 id={HEADING_ID} className="text-sm font-semibold text-foreground" style={{ fontFamily: "var(--font-heading)" }}>
        Questions YahBah couldn&apos;t answer
      </h3>
      {children}
    </section>
  );
}

function Question({
  q,
  factIds,
  saved,
  onSaved,
}: {
  q: UnresolvedQuestion;
  factIds: readonly string[];
  saved: SavedFact | undefined;
  onSaved: (saved: SavedFact) => void;
}) {
  const answerable = q.type !== "file";
  const [open, setOpen] = useState(q.status === "missing_fact" || q.status === "unsupported");
  const unsupported = q.status === "unsupported";
  const replaceable = unsupported ? factIds.filter((id) => !id.startsWith("profile.")) : [];
  const profileFields = unsupported
    ? factIds.filter((id) => id.startsWith("profile.")).map((id) => id.slice("profile.".length))
    : [];
  // A saved row keeps its form mounted (hidden) so "Edit answer" can reopen it with what was typed;
  // the answer never leaves the form's state.
  const [editing, setEditing] = useState(false);
  const formShown = answerable && (open || !!saved);

  return (
    <li className="space-y-1.5 py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-1">
        <p className="text-sm font-medium text-foreground">{q.label}</p>
        {saved ? (
          <span className="inline-flex items-center rounded-full border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 text-xs font-medium text-emerald-300">
            Saved
          </span>
        ) : (
          <span className="inline-flex items-center rounded-full border border-amber-500/25 bg-amber-500/10 px-2 py-0.5 text-xs font-medium text-amber-300">
            {STATUS_LABEL[q.status] ?? q.status.replace(/_/g, " ")}
          </span>
        )}
      </div>
      {q.reason && <p className="text-sm text-foreground/75">{q.reason}</p>}
      {/* An open form says this itself, next to the answer. */}
      {q.requested_info && !formShown && <p className="text-sm text-foreground/75">Needed: {q.requested_info}</p>}
      {saved && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1" hidden={editing}>
          <p role="status" className="text-sm text-emerald-200">
            Saved to your personal.yaml as <code className="font-mono">{saved.id}</code>
            {saved.replaced && (
              <>
                , replacing <code className="font-mono">{saved.replaced}</code>
              </>
            )}
            .
          </p>
          {answerable && (
            <Button variant="ghost" size="sm" onClick={() => setEditing(true)} className="text-cyan-300 hover:text-cyan-200">
              Edit answer
            </Button>
          )}
        </div>
      )}
      {formShown ? (
        <div hidden={!!saved && !editing}>
          <FactForm
            question={q}
            replaceable={replaceable}
            profileFields={profileFields}
            savedId={saved?.id}
            onSaved={(s) => {
              setEditing(false);
              onSaved(s);
            }}
          />
        </div>
      ) : (
        answerable && (
          <Button variant="ghost" size="sm" onClick={() => setOpen(true)} className="-ml-2.5 text-cyan-300 hover:text-cyan-200">
            Add a fact for this
          </Button>
        )
      )}
    </li>
  );
}

/** Retry from the panel: one confirmed click starts a new run, which reads the facts saved above. */
function RetryControl({ runId, unanswered }: { runId: string; unanswered: number }) {
  const queryClient = useQueryClient();
  const router = useRouter();
  const prompt = useRetryPrompt();
  const [confirming, setConfirming] = useState(false);

  const mutation = useMutation({
    mutationFn: () => retryRun(runId),
    meta: { inlineErrors: true },
    onSuccess: (response) => {
      setConfirming(false);
      retryStarted(queryClient, router, runId, response.run_id);
    },
  });

  return (
    <div className="space-y-2">
      {confirming ? (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-sm animate-fade-in">
          <span className="text-muted-foreground">
            {unanswered > 0 &&
              `${unanswered === 1 ? "1 question still has" : `${unanswered} questions still have`} no answer; the new run will probably stop there again. `}
            {prompt}
          </span>
          <Button size="sm" onClick={() => mutation.mutate()} disabled={mutation.isPending}>
            {mutation.isPending && <Loader2 className="animate-spin" aria-hidden />}
            Start new run
          </Button>
          <Button variant="ghost" size="sm" onClick={() => setConfirming(false)} disabled={mutation.isPending}>
            Never mind
          </Button>
        </div>
      ) : (
        <Button
          variant={unanswered === 0 ? "default" : "ghost"}
          size="sm"
          onClick={() => {
            mutation.reset();
            setConfirming(true);
          }}
          className={cn(unanswered > 0 && "text-muted-foreground hover:bg-cyan-500/10 hover:text-cyan-300")}
        >
          <RotateCw aria-hidden />
          {unanswered === 0 ? "Retry with these answers" : "Retry anyway"}
        </Button>
      )}
      {mutation.isError && <ApiErrorMessage title="The retry didn't start" error={asApiError(mutation.error)} />}
    </div>
  );
}

function RetryFooter({ runId, unanswered, canRetry }: { runId: string; unanswered: number; canRetry: boolean }) {
  return (
    <div className="space-y-2 border-t border-white/10 pt-3">
      <p className="text-xs text-muted-foreground">
        Answers are saved to your <code className="font-mono">personal.yaml</code> straight away. This run stays as
        it was; a retry starts a new one.
      </p>
      {canRetry && <RetryControl runId={runId} unanswered={unanswered} />}
    </div>
  );
}

/**
 * Why a `needs_answer` run stopped: each required question YahBah couldn't answer, with a form that
 * saves the answer as a verified fact, then a retry. `artifacts` undefined: still loading.
 * `canRetry`: the run lists the `retry` action.
 */
export function UnansweredQuestions({
  artifacts,
  runId,
  canRetry,
}: {
  artifacts: readonly Artifact[] | undefined;
  runId: string;
  canRetry: boolean;
}) {
  const artifact = artifacts && latestAnswerPlan(artifacts);
  const [saved, setSaved] = useState<Record<string, SavedFact>>({});

  const { data, isError } = useQuery<ParsedAnswerPlan>({
    queryKey: ["answer-plan", runId, artifact?.id],
    queryFn: async () => {
      const res = await fetch(artifactDownloadUrl(runId, artifact!.id));
      if (!res.ok) throw new Error(`answer_plan download failed: ${res.status}`);
      return parseAnswerPlan(await res.json());
    },
    enabled: !!artifact,
    staleTime: Infinity, // an artifact file never changes
  });

  if (artifacts && (!artifact || isError)) {
    return (
      <Panel>
        <p className="text-sm text-muted-foreground">Couldn&apos;t load the unanswered questions.</p>
      </Panel>
    );
  }

  if (!data) {
    return (
      <Panel busy>
        <div className="h-4 w-1/2 animate-pulse rounded bg-white/5" />
        <div className="h-16 animate-pulse rounded-lg bg-white/5" />
      </Panel>
    );
  }

  const blocking = data.questions.filter((q) => q.required);
  if (blocking.length === 0) return null;
  const unanswered = blocking.filter((q) => !saved[q.key]).length;

  return (
    <Panel>
      <p className="text-sm text-muted-foreground">Answer them here. Each answer is saved to your facts as verified by you.</p>
      <ul className="divide-y divide-white/10">
        {blocking.map((q) => (
          <Question
            key={q.key}
            q={q}
            factIds={data.factIds[q.key] ?? []}
            saved={saved[q.key]}
            onSaved={(fact) => setSaved((s) => ({ ...s, [q.key]: fact }))}
          />
        ))}
      </ul>
      <RetryFooter runId={runId} unanswered={unanswered} canRetry={canRetry} />
    </Panel>
  );
}
