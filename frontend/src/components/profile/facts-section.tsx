"use client";

import { Fragment, useId, useState } from "react";
import { Plus } from "lucide-react";
import { ApiErrorMessage } from "@/components/api-error-message";
import { FactEditor } from "@/components/profile/fact-editor";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { useFacts } from "@/lib/queries";
import { asApiError } from "@/lib/toast";
import type { FactValue } from "@/lib/types";

/** A fact value as one line of text. */
export function valueText(value: FactValue): string {
  if (Array.isArray(value)) return value.join(", ");
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return String(value);
}

const COLUMNS = 6;

/** The `facts:` list of the active user's personal.yaml: filter, edit in place, add, delete. */
export function FactsSection() {
  const headingId = useId();
  const { data, error, isPending } = useFacts();
  const [filter, setFilter] = useState("");
  // The open editor: a fact's id, "" for a new fact, null for none. One at a time.
  const [openId, setOpenId] = useState<string | null>(null);
  const close = () => setOpenId(null);

  const needle = filter.trim().toLowerCase();
  const facts = data?.facts ?? [];
  const shown = needle
    ? facts.filter((f) =>
        [f.id, f.kind, f.description, valueText(f.value)].some((s) => s.toLowerCase().includes(needle))
      )
    : facts;

  return (
    <section aria-labelledby={headingId} className="glass-panel space-y-4 rounded-xl p-4 sm:p-5">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h2 id={headingId} className="text-base font-semibold">
          Facts
          {data && <span className="ml-2 text-sm font-normal tabular-nums text-muted-foreground">{facts.length}</span>}
        </h2>
        <p className="text-xs text-muted-foreground">Verified answers YahBah gives on forms.</p>
        <div className="ml-auto flex flex-wrap items-center gap-2">
          {facts.length > 0 && (
            <Input
              type="search"
              aria-label="Filter facts"
              placeholder="Filter by id, kind or text"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              className="w-56 border-white/10 bg-white/5"
            />
          )}
          <Button type="button" size="sm" disabled={!data || openId === ""} onClick={() => setOpenId("")}>
            <Plus aria-hidden />
            Add fact
          </Button>
        </div>
      </div>

      {error && (
        <ApiErrorMessage
          title={data ? "Couldn't refresh your facts; showing the last list" : "Couldn't load your facts"}
          error={asApiError(error)}
        />
      )}

      {openId === "" && <FactEditor fact={null} onDone={close} />}

      {isPending ? (
        <div className="h-48 animate-pulse rounded-lg bg-white/5" aria-busy="true" aria-label="Loading your facts" />
      ) : !data ? null : facts.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No facts yet. Add one, or answer a needs_answer run&apos;s questions.
        </p>
      ) : shown.length === 0 ? (
        <p className="text-sm text-muted-foreground">No facts match &ldquo;{filter.trim()}&rdquo;.</p>
      ) : (
        <Table>
          <TableHeader>
            <TableRow className="border-white/10 hover:bg-transparent">
              <TableHead>Id</TableHead>
              <TableHead>Value</TableHead>
              <TableHead>Kind</TableHead>
              <TableHead>Where</TableHead>
              <TableHead>Sensitivity</TableHead>
              <TableHead>
                <span className="sr-only">Actions</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {shown.map((f) => {
              const open = openId === f.id;
              const text = valueText(f.value);
              return (
                <Fragment key={f.id}>
                  <TableRow className="border-white/10">
                    <TableCell className="font-mono text-xs">{f.id}</TableCell>
                    <TableCell className="max-w-xs">
                      {f.placeholder ? (
                        <div className="flex flex-col items-start gap-0.5">
                          <Badge variant="outline" className="border-amber-500/40 bg-amber-500/10 text-amber-200">
                            Placeholder
                          </Badge>
                          <span className="text-xs text-muted-foreground">Ignored until you give it a real value</span>
                        </div>
                      ) : (
                        <span className="block truncate" title={text}>
                          {text}
                        </span>
                      )}
                    </TableCell>
                    <TableCell className="font-mono text-xs text-muted-foreground">{f.kind}</TableCell>
                    <TableCell className="text-muted-foreground">{f.jurisdiction ?? "—"}</TableCell>
                    <TableCell>
                      {f.sensitivity !== "normal" && (
                        <Badge variant="outline" className="border-violet-400/40 text-violet-200">
                          {f.sensitivity === "legal" ? "Legal" : "EEO"}
                        </Badge>
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        aria-label={`Edit ${f.id}`}
                        aria-expanded={open}
                        onClick={() => setOpenId(open ? null : f.id)}
                      >
                        Edit
                      </Button>
                    </TableCell>
                  </TableRow>
                  {open && (
                    <TableRow className="border-white/10 hover:bg-transparent">
                      <TableCell colSpan={COLUMNS} className="whitespace-normal">
                        <FactEditor fact={f} onDone={close} />
                      </TableCell>
                    </TableRow>
                  )}
                </Fragment>
              );
            })}
          </TableBody>
        </Table>
      )}
    </section>
  );
}
