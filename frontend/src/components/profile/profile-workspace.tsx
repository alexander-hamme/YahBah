"use client";

import { AccountForm } from "@/components/profile/account-form";
import { FactsSection } from "@/components/profile/facts-section";
import { ProfileForm } from "@/components/profile/profile-form";
import { useActiveUser } from "@/lib/queries";

/** The Profile page: the active user's account, and the `profile:` section and `facts:` list of their personal.yaml. */
export function ProfileWorkspace() {
  const user = useActiveUser();
  // Keyed by user: unsaved edits never carry over to another user after a switch elsewhere.
  const userKey = user?.id ?? "none";
  return (
    <div className="mx-auto max-w-5xl space-y-8 px-4 py-6 sm:px-6 animate-fade-in">
      <div>
        <h1 className="text-2xl font-bold tracking-tight">Profile</h1>
        <p className="mt-0.5 text-sm text-muted-foreground">
          {user
            ? `Saved to config/users/${user.slug}/personal.yaml and the database; new runs for ${user.name} use it.`
            : "What YahBah knows about you, used by new runs."}
        </p>
      </div>
      <AccountForm />
      <ProfileForm key={`profile-${userKey}`} />
      <FactsSection key={`facts-${userKey}`} />
    </div>
  );
}
