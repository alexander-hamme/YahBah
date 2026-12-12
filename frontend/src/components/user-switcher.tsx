"use client";

import { useEffect, useId, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { AlertTriangle, Loader2, RotateCw, UserPlus } from "lucide-react";
import { ApiErrorMessage } from "@/components/api-error-message";
import { FIELD, LABEL } from "@/components/fact-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { createUser, setActiveUser } from "@/lib/api";
import { USERS_KEY, otherUsersData, useHydrated, useUsers } from "@/lib/queries";
import { asApiError, toast } from "@/lib/toast";
import type { User, UsersResponse } from "@/lib/types";
import { parseEmails, slugify } from "@/lib/users";
import { cn } from "@/lib/utils";

/**
 * Forget what was cached for whoever was active before `userId`. Requests in flight may have
 * been made for them, so all are cancelled first and none can land after the switch (a stale
 * GET /users would even switch this tab back); the caller refetches. Their profile, facts and
 * settings are removed: never shown, edited or saved as the new user's.
 */
async function forgetPreviousUser(queryClient: QueryClient, userId: string) {
  await queryClient.cancelQueries();
  queryClient.removeQueries({ predicate: otherUsersData(userId) });
}

/**
 * The header's user picker. The active user is server-side (one for the dashboard, worker and
 * pollers), so switching here switches it everywhere: every cached query is refetched for the
 * new user and the page goes back to the applications list.
 */
export function UserSwitcher() {
  const hydrated = useHydrated();
  const router = useRouter();
  const queryClient = useQueryClient();
  const selectId = useId();
  const { data, isPending, isError, error, refetch, isFetching } = useUsers();
  const [creating, setCreating] = useState(false);
  // The active user this tab last showed. Another one arriving means someone switched elsewhere.
  const shownActive = useRef<string | null>(null);

  const activate = useMutation({
    mutationFn: setActiveUser,
    meta: { errorTitle: "Couldn't switch user" },
    onSuccess: async (resp: UsersResponse) => {
      shownActive.current = resp.active_user_id;
      await forgetPreviousUser(queryClient, resp.active_user_id);
      queryClient.setQueryData(USERS_KEY, resp);
      void queryClient.invalidateQueries();
      router.push("/applications");
      const user = resp.users.find((u) => u.id === resp.active_user_id);
      toast.success(`Switched to ${user?.name ?? "another user"}`);
    },
  });

  const activeId = data?.active_user_id;
  useEffect(() => {
    if (!activeId) return;
    const previous = shownActive.current;
    shownActive.current = activeId;
    if (previous === null || previous === activeId) return;
    // Everything cached belongs to the previous user.
    void forgetPreviousUser(queryClient, activeId).then(() => queryClient.invalidateQueries());
    const user = queryClient.getQueryData<UsersResponse>(USERS_KEY)?.users.find((u) => u.id === activeId);
    toast.info(`Now acting for ${user?.name ?? "another user"}`, "The active user was switched in another tab.");
  }, [activeId, queryClient]);

  if (!hydrated) return null;

  const newUser = (
    <div className="relative">
      <Button
        type="button"
        variant="ghost"
        size="icon-sm"
        aria-label="New user"
        title="New user"
        aria-expanded={creating}
        onClick={() => setCreating((open) => !open)}
      >
        <UserPlus aria-hidden />
      </Button>
      {creating && (
        <NewUserForm
          onCancel={() => setCreating(false)}
          onCreated={(user) => {
            setCreating(false);
            activate.mutate(user.id);
          }}
        />
      )}
    </div>
  );

  if (isError) {
    // Never guess who the runs belong to. Creating a user still works (and fixes "no active user").
    return (
      <div className="flex items-center gap-1">
        <button
          type="button"
          onClick={() => refetch()}
          title={`Can't load users: ${error.message} Click to retry.`}
          className="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-1 text-xs font-semibold text-amber-300 hover:bg-amber-500/20"
        >
          {isFetching ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden />
          ) : (
            <AlertTriangle className="h-3.5 w-3.5" aria-hidden />
          )}
          User unknown
          <RotateCw className="h-3 w-3 opacity-60" aria-hidden />
        </button>
        {newUser}
      </div>
    );
  }

  if (isPending) {
    return <span className="h-7 w-36 animate-pulse rounded-lg bg-white/5" aria-busy="true" aria-label="Loading users" />;
  }

  const selected = activate.isPending ? activate.variables : data.active_user_id;

  return (
    <div className="flex items-center gap-1.5">
      <label htmlFor={selectId} className="sr-only text-xs text-muted-foreground sm:not-sr-only">
        User
      </label>
      <div className="relative">
        <select
          id={selectId}
          value={selected}
          disabled={activate.isPending}
          aria-busy={activate.isPending}
          onChange={(e) => activate.mutate(e.target.value)}
          className={cn(
            "h-7 max-w-44 truncate rounded-lg border border-white/10 bg-white/[0.04] pl-2.5 pr-7 text-xs font-semibold text-foreground",
            "focus:outline-none focus-visible:ring-2 focus-visible:ring-cyan-400/60",
            activate.isPending && "cursor-wait"
          )}
        >
          {data.users.map((u) => (
            <option key={u.id} value={u.id} className="bg-[#0d121c]">
              {/* Two users may share a name; the slug tells them apart. */}
              {data.users.some((o) => o.id !== u.id && o.name === u.name) ? `${u.name} (${u.slug})` : u.name}
            </option>
          ))}
        </select>
        {activate.isPending && (
          <Loader2 className="pointer-events-none absolute right-2 top-1.5 h-3.5 w-3.5 animate-spin" aria-hidden />
        )}
      </div>
      {newUser}
    </div>
  );
}

/** The inline "New user" form: create the user, then the switcher activates it. */
function NewUserForm({ onCreated, onCancel }: { onCreated: (user: User) => void; onCancel: () => void }) {
  const id = useId();
  const queryClient = useQueryClient();
  const nameRef = useRef<HTMLInputElement>(null);
  const [name, setName] = useState("");
  // null: not touched, follows the name (and the server derives it).
  const [slug, setSlug] = useState<string | null>(null);
  const [emails, setEmails] = useState("");

  const create = useMutation({
    mutationFn: createUser,
    meta: { inlineErrors: true },
    onSuccess: (user) => {
      void queryClient.invalidateQueries({ queryKey: USERS_KEY });
      onCreated(user);
    },
  });

  useEffect(() => nameRef.current?.focus(), []);

  const shownSlug = slug ?? slugify(name);
  const pending = create.isPending;

  return (
    <form
      aria-label="New user"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate({
          name: name.trim(),
          ...(slug === null ? {} : { slug: slug.trim() }),
          alert_emails: parseEmails(emails),
        });
      }}
      onKeyDown={(e) => {
        if (e.key === "Escape" && !pending) onCancel();
      }}
      className="absolute right-0 top-full z-50 mt-2 w-80 space-y-3 rounded-xl border border-white/10 bg-[#0d121c]/95 p-4 shadow-xl backdrop-blur"
    >
      <p className="text-sm font-semibold">New user</p>
      <fieldset disabled={pending} className="space-y-3">
        <div className="space-y-1">
          <label htmlFor={`${id}-name`} className={LABEL}>
            Name
          </label>
          <Input
            ref={nameRef}
            id={`${id}-name`}
            value={name}
            maxLength={80}
            autoComplete="off"
            onChange={(e) => setName(e.target.value)}
            className="border-white/10 bg-white/5"
          />
        </div>
        <div className="space-y-1">
          <label htmlFor={`${id}-slug`} className={LABEL}>
            Slug
          </label>
          <Input
            id={`${id}-slug`}
            value={shownSlug}
            maxLength={40}
            autoComplete="off"
            aria-describedby={`${id}-slug-hint`}
            onChange={(e) => setSlug(e.target.value)}
            className="border-white/10 bg-white/5 font-mono"
          />
          <p id={`${id}-slug-hint`} className="text-xs text-muted-foreground">
            Their files go in config/users/{shownSlug || "…"}/. Can&apos;t be changed later.
          </p>
        </div>
        <div className="space-y-1">
          <label htmlFor={`${id}-emails`} className={LABEL}>
            Connected job emails
          </label>
          <textarea
            id={`${id}-emails`}
            value={emails}
            rows={3}
            aria-describedby={`${id}-emails-hint`}
            onChange={(e) => setEmails(e.target.value)}
            className={FIELD}
          />
          <p id={`${id}-emails-hint`} className="text-xs text-muted-foreground">
            Gmail job alerts sent to these addresses are queued for this user. One per line.
          </p>
        </div>
      </fieldset>
      {create.isError && <ApiErrorMessage title="Couldn't create the user" error={asApiError(create.error)} />}
      <div className="flex items-center justify-end gap-2">
        <Button type="button" variant="ghost" size="sm" disabled={pending} onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" size="sm" disabled={pending || !name.trim()}>
          {pending && <Loader2 className="animate-spin" aria-hidden />}
          Create and switch
        </Button>
      </div>
    </form>
  );
}
