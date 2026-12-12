"use client";

import { useId, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Loader2, Plus } from "lucide-react";
import { ApiErrorMessage } from "@/components/api-error-message";
import { FIELD, LABEL, RADIO } from "@/components/fact-form";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { saveProfile } from "@/lib/api";
import { profileKey, useActiveUser, useProfile } from "@/lib/queries";
import { asApiError, toast } from "@/lib/toast";
import type { Education, ProfileResponse, ProfileUpdate, WorkExperience } from "@/lib/types";

// The `profile:` section of the active user's personal.yaml as a form. The server validates and writes both the
// file and the database copy runs read; this form only shapes what was typed into a PUT /profile body.

/** The form's state: every control's text as typed; `toUpdate` turns it into the PUT body. */
export interface ProfileDraft {
  full_name: string;
  email: string;
  phone: string;
  location: string;
  linkedin_url: string;
  github_url: string;
  portfolio_url: string;
  resume_path: string;
  yearsText: string;
  skillsText: string;
  work_experience: WorkExperience[];
  education: Education[];
  bio: string;
  cover_letter_filename: string;
  cover_letter_prompt: string;
}

const BLANK_ROLE: WorkExperience = {
  title: "",
  company: "",
  location: "",
  duration: "",
  use_in_custom_prompts: true,
  summary: "",
};

const BLANK_EDUCATION: Education = {
  school: "",
  degree_type: "",
  discipline: "",
  start_month: "",
  start_year: "",
  end_month: "",
  end_year: "",
  gpa: "",
};

/** The draft for what the server has (blank when the file has no `profile:` yet). */
export function draftFromResponse(data: ProfileResponse): ProfileDraft {
  const p = data.profile;
  return {
    full_name: p?.full_name ?? "",
    email: p?.email ?? "",
    phone: p?.phone ?? "",
    location: p?.location ?? "",
    linkedin_url: p?.linkedin_url ?? "",
    github_url: p?.github_url ?? "",
    portfolio_url: p?.portfolio_url ?? "",
    resume_path: p?.resume_path ?? "",
    yearsText: p ? String(p.years_of_experience ?? 0) : "",
    skillsText: (p?.skills ?? []).join("\n"),
    work_experience: (p?.work_experience ?? []).map((e) => ({ ...BLANK_ROLE, ...e })),
    education: (p?.education ?? []).map((e) => ({ ...BLANK_EDUCATION, ...e })),
    bio: p?.bio ?? "",
    cover_letter_filename: p?.cover_letter_filename ?? "cover_letter.pdf",
    cover_letter_prompt: data.cover_letter_prompt,
  };
}

/** The PUT /profile body: skills split on lines and commas; blank URLs and bio as null. */
export function toUpdate(d: ProfileDraft): ProfileUpdate {
  return {
    full_name: d.full_name,
    email: d.email,
    phone: d.phone,
    location: d.location,
    linkedin_url: d.linkedin_url.trim() || null,
    github_url: d.github_url.trim() || null,
    portfolio_url: d.portfolio_url.trim() || null,
    resume_path: d.resume_path,
    years_of_experience: Number(d.yearsText) || 0,
    skills: d.skillsText
      .split(/[\n,]/)
      .map((s) => s.trim())
      .filter(Boolean),
    work_experience: d.work_experience,
    education: d.education,
    bio: d.bio.trim() ? d.bio : null,
    cover_letter_filename: d.cover_letter_filename,
    cover_letter_prompt: d.cover_letter_prompt,
  };
}

const INPUT = "border-white/10 bg-white/5";

/** A labelled text input or textarea. */
function Field({
  label,
  value,
  onChange,
  hint,
  rows,
  className,
  ...input
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  hint?: string;
  /** Renders a textarea with this many rows. */
  rows?: number;
  className?: string;
  type?: string;
  inputMode?: React.HTMLAttributes<HTMLInputElement>["inputMode"];
  maxLength?: number;
  autoComplete?: string;
  mono?: boolean;
}) {
  const id = useId();
  const hintId = hint ? `${id}-hint` : undefined;
  const { mono, ...rest } = input;
  return (
    <div className={`space-y-1 ${className ?? ""}`}>
      <label htmlFor={id} className={LABEL}>
        {label}
      </label>
      {rows ? (
        <textarea
          id={id}
          value={value}
          rows={rows}
          maxLength={rest.maxLength}
          aria-describedby={hintId}
          onChange={(e) => onChange(e.target.value)}
          className={FIELD}
        />
      ) : (
        <Input
          id={id}
          value={value}
          aria-describedby={hintId}
          onChange={(e) => onChange(e.target.value)}
          className={`${INPUT} ${mono ? "font-mono" : ""}`}
          {...rest}
        />
      )}
      {hint && (
        <p id={hintId} className="text-xs text-muted-foreground">
          {hint}
        </p>
      )}
    </div>
  );
}

function Section({ title, children, action }: { title: string; children: React.ReactNode; action?: React.ReactNode }) {
  const id = useId();
  return (
    <section aria-labelledby={id} className="glass-panel space-y-4 rounded-xl p-4 sm:p-5">
      <div className="flex items-center justify-between gap-2">
        <h2 id={id} className="text-base font-semibold">
          {title}
        </h2>
        {action}
      </div>
      {children}
    </section>
  );
}

const CARD = "space-y-3 rounded-lg border border-white/10 bg-black/20 p-3";

export function ProfileForm() {
  const queryClient = useQueryClient();
  const userId = useActiveUser()?.id;
  // Undefined (a skeleton, no inputs) until the active user's own profile arrives: never another user's.
  const { data, error, isPending, refetch, isRefetching } = useProfile();
  // null: nothing edited, the form shows what the server has (and follows it when it changes).
  const [edited, setEdited] = useState<ProfileDraft | null>(null);
  // Edits belong to the user they were typed for: dropped when the active user changes.
  const [draftOwner, setDraftOwner] = useState(userId);
  if (draftOwner !== userId) {
    setDraftOwner(userId);
    setEdited(null);
  }

  const mutation = useMutation({
    mutationFn: saveProfile,
    meta: { inlineErrors: true },
    // The user whose profile was on screen when Save was pressed: the response is theirs.
    onMutate: () => ({ userId }),
    onSuccess: (resp, _body, { userId: owner }) => {
      if (owner) queryClient.setQueryData(profileKey(owner), resp);
      setEdited(null);
      toast.success("Profile saved", "New runs use it.");
    },
  });

  if (isPending) {
    return <div className="h-96 animate-pulse rounded-xl bg-white/5" aria-busy="true" aria-label="Loading your profile" />;
  }
  if (!data) {
    return (
      <div className="space-y-2">
        <ApiErrorMessage title="Couldn't load your profile" error={asApiError(error)} />
        <Button type="button" variant="outline" size="sm" disabled={isRefetching} onClick={() => refetch()}>
          Retry
        </Button>
      </div>
    );
  }

  const saved = draftFromResponse(data);
  const draft = edited ?? saved;
  const dirty = edited !== null && JSON.stringify(toUpdate(edited)) !== JSON.stringify(toUpdate(saved));
  const pending = mutation.isPending;
  const set = <K extends keyof ProfileDraft>(key: K, value: ProfileDraft[K]) =>
    setEdited((d) => ({ ...(d ?? saved), [key]: value }));
  const setRole = (i: number, patch: Partial<WorkExperience>) =>
    set(
      "work_experience",
      draft.work_experience.map((e, j) => (j === i ? { ...e, ...patch } : e))
    );
  const setEducation = (i: number, patch: Partial<Education>) =>
    set(
      "education",
      draft.education.map((e, j) => (j === i ? { ...e, ...patch } : e))
    );
  const saveError = mutation.isError ? asApiError(mutation.error) : null;

  return (
    <form
      aria-label="Profile"
      noValidate
      onSubmit={(e) => {
        e.preventDefault();
        mutation.mutate(toUpdate(draft));
      }}
      className="space-y-5"
    >
      {error && (
        <ApiErrorMessage title="Couldn't refresh your profile; showing the last copy" error={asApiError(error)} />
      )}
      {data.profile === null ? (
        <p role="status" className="rounded-lg border border-cyan-500/25 bg-cyan-500/10 px-3 py-2 text-sm text-cyan-100">
          No profile yet. Fill this in and save.
        </p>
      ) : (
        !data.db_in_sync && (
          <p
            role="status"
            className="rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-100"
          >
            The copy runs read is out of date (personal.yaml was edited by hand?). Save profile to update it.
          </p>
        )
      )}

      <fieldset disabled={pending} className="space-y-5">
        <Section title="Contact & basics">
          <div className="grid gap-3 sm:grid-cols-2">
            <Field label="Full name" value={draft.full_name} onChange={(v) => set("full_name", v)} autoComplete="name" />
            <Field label="Email" type="email" value={draft.email} onChange={(v) => set("email", v)} autoComplete="email" />
            <Field label="Phone" type="tel" value={draft.phone} onChange={(v) => set("phone", v)} autoComplete="tel" />
            <Field label="Location" value={draft.location} onChange={(v) => set("location", v)} />
            <Field label="LinkedIn URL" type="url" value={draft.linkedin_url} onChange={(v) => set("linkedin_url", v)} />
            <Field label="GitHub URL" type="url" value={draft.github_url} onChange={(v) => set("github_url", v)} />
            <Field
              label="Portfolio URL"
              type="url"
              value={draft.portfolio_url}
              onChange={(v) => set("portfolio_url", v)}
            />
            <Field
              label="Years of experience"
              inputMode="numeric"
              value={draft.yearsText}
              onChange={(v) => set("yearsText", v)}
              className="[&_input]:max-w-28"
            />
            <Field
              label="Resume path"
              mono
              value={draft.resume_path}
              onChange={(v) => set("resume_path", v)}
              hint="Absolute path to the PDF YahBah uploads"
              className="sm:col-span-2"
            />
            <Field
              label="Skills"
              rows={4}
              value={draft.skillsText}
              onChange={(v) => set("skillsText", v)}
              hint="One per line (commas work too)."
            />
            <Field label="Bio" rows={4} maxLength={4000} value={draft.bio} onChange={(v) => set("bio", v)} />
          </div>
        </Section>

        <Section
          title="Work experience"
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => set("work_experience", [...draft.work_experience, { ...BLANK_ROLE }])}
            >
              <Plus aria-hidden />
              Add role
            </Button>
          }
        >
          {draft.work_experience.length === 0 ? (
            <p className="text-sm text-muted-foreground">No roles yet.</p>
          ) : (
            draft.work_experience.map((role, i) => (
              <fieldset key={i} aria-label={`Role ${i + 1}`} className={CARD}>
                <div className="grid gap-3 sm:grid-cols-2">
                  <Field label="Title" value={role.title} onChange={(v) => setRole(i, { title: v })} />
                  <Field label="Company" value={role.company} onChange={(v) => setRole(i, { company: v })} />
                  <Field label="Location" value={role.location} onChange={(v) => setRole(i, { location: v })} />
                  <Field
                    label="Duration"
                    value={role.duration}
                    onChange={(v) => setRole(i, { duration: v })}
                    hint="e.g. Jan 2021 – Present"
                  />
                  <Field
                    label="Summary"
                    rows={3}
                    maxLength={4000}
                    value={role.summary}
                    onChange={(v) => setRole(i, { summary: v })}
                    className="sm:col-span-2"
                  />
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <label className="inline-flex items-center gap-1.5 text-sm text-foreground">
                    <input
                      type="checkbox"
                      checked={role.use_in_custom_prompts}
                      onChange={(e) => setRole(i, { use_in_custom_prompts: e.target.checked })}
                      className={RADIO}
                    />
                    Use in cover letters and prompts
                  </label>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    aria-label={`Remove role ${i + 1}`}
                    onClick={() =>
                      set(
                        "work_experience",
                        draft.work_experience.filter((_, j) => j !== i)
                      )
                    }
                  >
                    Remove
                  </Button>
                </div>
              </fieldset>
            ))
          )}
        </Section>

        <Section
          title="Education"
          action={
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => set("education", [...draft.education, { ...BLANK_EDUCATION }])}
            >
              <Plus aria-hidden />
              Add education
            </Button>
          }
        >
          {draft.education.length === 0 ? (
            <p className="text-sm text-muted-foreground">No education yet.</p>
          ) : (
            draft.education.map((ed, i) => (
              <fieldset key={i} aria-label={`Education ${i + 1}`} className={CARD}>
                <div className="grid gap-3 sm:grid-cols-4">
                  <Field
                    label="School"
                    value={ed.school}
                    onChange={(v) => setEducation(i, { school: v })}
                    className="sm:col-span-2"
                  />
                  <Field label="Degree" value={ed.degree_type} onChange={(v) => setEducation(i, { degree_type: v })} />
                  <Field
                    label="Discipline"
                    value={ed.discipline}
                    onChange={(v) => setEducation(i, { discipline: v })}
                  />
                  <Field
                    label="Start month"
                    value={ed.start_month}
                    onChange={(v) => setEducation(i, { start_month: v })}
                  />
                  <Field label="Start year" value={ed.start_year} onChange={(v) => setEducation(i, { start_year: v })} />
                  <Field label="End month" value={ed.end_month} onChange={(v) => setEducation(i, { end_month: v })} />
                  <Field label="End year" value={ed.end_year} onChange={(v) => setEducation(i, { end_year: v })} />
                  <Field label="GPA" value={ed.gpa} onChange={(v) => setEducation(i, { gpa: v })} />
                </div>
                <div className="flex justify-end">
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    aria-label={`Remove education ${i + 1}`}
                    onClick={() =>
                      set(
                        "education",
                        draft.education.filter((_, j) => j !== i)
                      )
                    }
                  >
                    Remove
                  </Button>
                </div>
              </fieldset>
            ))
          )}
        </Section>

        <Section title="Cover letter">
          <div className="grid gap-3">
            <Field
              label="Cover letter file name"
              mono
              value={draft.cover_letter_filename}
              onChange={(v) => set("cover_letter_filename", v)}
              hint="File name of the generated PDF"
              className="max-w-sm"
            />
            <Field
              label="Cover letter prompt"
              rows={8}
              maxLength={8000}
              value={draft.cover_letter_prompt}
              onChange={(v) => set("cover_letter_prompt", v)}
              hint="Leave empty to use YahBah's default prompt."
            />
          </div>
        </Section>
      </fieldset>

      <div className="sticky bottom-0 z-10 -mx-1 space-y-2 rounded-xl border border-white/10 bg-[#0d121c]/95 px-4 py-3 backdrop-blur">
        {saveError && <ApiErrorMessage title="Couldn't save your profile" error={saveError} />}
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
          <p className="mr-auto text-sm text-muted-foreground" aria-live="polite">
            {dirty ? "Unsaved changes" : "No unsaved changes"}
          </p>
          {dirty && (
            <Button
              type="button"
              variant="ghost"
              size="sm"
              disabled={pending}
              onClick={() => {
                setEdited(null);
                mutation.reset();
              }}
            >
              Discard
            </Button>
          )}
          <Button type="submit" size="sm" disabled={pending || !(dirty || !data.db_in_sync)}>
            {pending && <Loader2 className="animate-spin" aria-hidden />}
            Save profile
          </Button>
        </div>
      </div>
    </form>
  );
}
