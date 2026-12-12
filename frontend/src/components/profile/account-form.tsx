"use client";

import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2 } from "lucide-react";
import { ApiErrorMessage } from "@/components/api-error-message";
import { FIELD, LABEL } from "@/components/fact-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { deleteUser, updateUser } from "@/lib/api";
import { USERS_KEY, useUsers } from "@/lib/queries";
import { asApiError, toast } from "@/lib/toast";
import type { User, UsersResponse } from "@/lib/types";
import { parseEmails } from "@/lib/users";

interface AccountDraft {
  /** The user the draft was typed for: a switch elsewhere drops it. */
  userId: string;
  name: string;
  emailsText: string;
}

function sameEmails(a: readonly string[], b: readonly string[]): boolean {
  const norm = (list: readonly string[]) => [...new Set(list.map((e) => e.toLowerCase()))].sort().join("\n");
  return norm(a) === norm(b);
}

/**
 * The active user's account: name and the Gmail addresses whose job alerts are queued for them.
 * Other users can be deleted here; the active one can't (the server refuses), so switch first.
 */
export function AccountForm() {
  const id = useId();
  const queryClient = useQueryClient();
  const { data, error, isPending, refetch, isRefetching } = useUsers();
  // null: nothing edited, the form shows what the server has.
  const [edited, setEdited] = useState<AccountDraft | null>(null);
  const [confirming, setConfirming] = useState<string | null>(null);

  const save = useMutation({
    mutationFn: ({ userId, ...body }: { userId: string; name: string; alert_emails: string[] }) =>
      updateUser(userId, body),
    meta: { inlineErrors: true },
    onSuccess: (user) => {
      queryClient.setQueryData<UsersResponse>(USERS_KEY, (old) =>
        old ? { ...old, users: old.users.map((u) => (u.id === user.id ? user : u)) } : old
      );
      setEdited(null);
      toast.success(
        "Account saved",
        user.alert_emails.length ? undefined : "No connected job emails: alerts won't be queued for this user."
      );
    },
  });

  const remove = useMutation({
    mutationFn: (user: User) => deleteUser(user.id),
    meta: { inlineErrors: true },
    onError: () => setConfirming(null),
    onSuccess: (_none, user) => {
      setConfirming(null);
      queryClient.setQueryData<UsersResponse>(USERS_KEY, (old) =>
        old ? { ...old, users: old.users.filter((u) => u.id !== user.id) } : old
      );
      void queryClient.invalidateQueries({ queryKey: USERS_KEY });
      toast.success(`Deleted ${user.name}`, `Their files in config/users/${user.slug}/ were left on disk.`);
    },
  });

  if (isPending) {
    return <div className="h-48 animate-pulse rounded-xl bg-white/5" aria-busy="true" aria-label="Loading the account" />;
  }
  if (!data) {
    return (
      <div className="space-y-2">
        <ApiErrorMessage title="Couldn't load the account" error={asApiError(error)} />
        <Button type="button" variant="outline" size="sm" disabled={isRefetching} onClick={() => refetch()}>
          Retry
        </Button>
      </div>
    );
  }

  const user = data.users.find((u) => u.id === data.active_user_id);
  if (!user) {
    return (
      <p role="status" className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-100">
        The active user isn&apos;t in the user list. Pick one in the header.
      </p>
    );
  }

  const draft: AccountDraft =
    edited?.userId === user.id
      ? edited
      : { userId: user.id, name: user.name, emailsText: user.alert_emails.join("\n") };
  const emails = parseEmails(draft.emailsText);
  const dirty = draft.name.trim() !== user.name || !sameEmails(emails, user.alert_emails);
  const set = (patch: Partial<Omit<AccountDraft, "userId">>) => setEdited({ ...draft, ...patch });
  const others = data.users.filter((u) => u.id !== user.id);
  const saveError = save.isError ? asApiError(save.error) : null;

  return (
    <section aria-labelledby={`${id}-title`} className="glass-panel space-y-4 rounded-xl p-4 sm:p-5">
      <h2 id={`${id}-title`} className="text-base font-semibold">
        Account: {user.name} <span className="font-mono text-sm font-normal text-muted-foreground">({user.slug})</span>
      </h2>

      <form
        aria-label="Account"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          save.mutate({ userId: user.id, name: draft.name.trim(), alert_emails: emails });
        }}
        className="space-y-3"
      >
        <fieldset disabled={save.isPending} className="grid gap-3 sm:grid-cols-2">
          <div className="space-y-1">
            <label htmlFor={`${id}-name`} className={LABEL}>
              Name
            </label>
            <Input
              id={`${id}-name`}
              value={draft.name}
              maxLength={80}
              autoComplete="off"
              onChange={(e) => set({ name: e.target.value })}
              className="border-white/10 bg-white/5"
            />
          </div>
          <div className="space-y-1">
            <label htmlFor={`${id}-emails`} className={LABEL}>
              Connected job emails
            </label>
            <textarea
              id={`${id}-emails`}
              value={draft.emailsText}
              rows={3}
              aria-describedby={`${id}-emails-hint`}
              onChange={(e) => set({ emailsText: e.target.value })}
              className={FIELD}
            />
            <p id={`${id}-emails-hint`} className="text-xs text-muted-foreground">
              Gmail job alerts sent to these addresses are queued for {user.name}. One per line.
            </p>
          </div>
        </fieldset>
        {saveError && <ApiErrorMessage title="Couldn't save the account" error={saveError} />}
        <div className="flex flex-wrap items-center justify-end gap-2">
          {dirty && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={save.isPending}
              onClick={() => {
                setEdited(null);
                save.reset();
              }}
            >
              Discard
            </Button>
          )}
          <Button type="submit" size="sm" disabled={save.isPending || !dirty || !draft.name.trim()}>
            {save.isPending && <Loader2 className="animate-spin" aria-hidden />}
            Save account
          </Button>
        </div>
      </form>

      <div className="space-y-2 border-t border-white/10 pt-4">
        <h3 className="text-sm font-semibold">Other users</h3>
        {others.length === 0 ? (
          <p className="text-sm text-muted-foreground">None. Add one with the New user button in the header.</p>
        ) : (
          <>
            <p className="text-xs text-muted-foreground">
              To delete {user.name}, switch to another user first. A user with runs or scheduled jobs can&apos;t be
              deleted.
            </p>
            <ul className="divide-y divide-white/5">
              {others.map((other) => {
                const failed = remove.isError && remove.variables?.id === other.id ? asApiError(remove.error) : null;
                const deleting = remove.isPending && remove.variables?.id === other.id;
                return (
                  <li key={other.id} className="space-y-2 py-2">
                    <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
                      <p className="mr-auto text-sm">
                        {other.name} <span className="font-mono text-xs text-muted-foreground">({other.slug})</span>
                      </p>
                      {confirming === other.id ? (
                        <div role="group" aria-label={`Confirm deleting ${other.name}`} className="flex items-center gap-2">
                          <span className="text-sm text-red-200">
                            Delete {other.name}? Files in config/users/{other.slug}/ stay on disk.
                          </span>
                          <Button
                            type="button"
                            variant="destructive"
                            size="sm"
                            disabled={remove.isPending}
                            onClick={() => remove.mutate(other)}
                          >
                            {deleting && <Loader2 className="animate-spin" aria-hidden />}
                            Yes, delete
                          </Button>
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            disabled={remove.isPending}
                            onClick={() => setConfirming(null)}
                          >
                            Never mind
                          </Button>
                        </div>
                      ) : (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          aria-label={`Delete user ${other.name}`}
                          disabled={remove.isPending}
                          onClick={() => {
                            remove.reset();
                            setConfirming(other.id);
                          }}
                          className="text-red-300 hover:text-red-200"
                        >
                          Delete user
                        </Button>
                      )}
                    </div>
                    {failed && <ApiErrorMessage title={`Couldn't delete ${other.name}`} error={failed} />}
                  </li>
                );
              })}
            </ul>
          </>
        )}
      </div>
    </section>
  );
}
