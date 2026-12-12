import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ProfileWorkspace } from "@/components/profile/profile-workspace";
import { SubmissionModeControl } from "@/components/submission-mode-control";
import { UserSwitcher } from "@/components/user-switcher";
import { USERS_KEY } from "@/lib/queries";
import type { FactList, FactRecord, Profile, ProfileResponse, User, UsersResponse } from "@/lib/types";
import { mockApi, renderWithClient, SETTINGS_REVIEW, type ApiCall, type Reply } from "@/test/render";

// After a user switch, nothing cached for the previous user may be shown, edited or saved as the
// new one's: until the new user's GET /profile, /facts and /settings answer, their editors show
// their loading state. (The bug: a keystroke in that gap snapshotted the previous user's
// profile, and Save wrote it into the new user's personal.yaml and database row.)

const ADA: User = {
  id: "u-ada",
  slug: "default",
  name: "Ada Example",
  alert_emails: [],
  created_at: "2026-01-01T00:00:00Z",
};
const BOB: User = { ...ADA, id: "u-bob", slug: "bob-example", name: "Bob Example", created_at: "2026-02-01T00:00:00Z" };

function profile(over: Partial<Profile>): ProfileResponse {
  return {
    profile: {
      full_name: "",
      email: "",
      phone: "",
      location: "",
      linkedin_url: null,
      github_url: null,
      portfolio_url: null,
      resume_path: "",
      years_of_experience: 3,
      skills: [],
      work_experience: [],
      education: [],
      bio: "",
      cover_letter_filename: "cover_letter.pdf",
      ...over,
    },
    cover_letter_prompt: "",
    db_in_sync: true,
  };
}
const ADA_PROFILE = profile({ full_name: "Ada Profile", email: "ada@profile.test", resume_path: "/ada/resume.pdf" });
const BOB_PROFILE = profile({ full_name: "Bob Profile", email: "bob@profile.test", resume_path: "/bob/resume.pdf" });

function facts(id: string, value: string): FactList {
  const fact: FactRecord = {
    id,
    kind: id,
    data_type: "text",
    value,
    description: `Your ${id}`,
    aliases: [],
    examples: [],
    guidance: "",
    jurisdiction: null,
    applies_to: "",
    source: "applicant_verified",
    sensitivity: "normal",
    placeholder: false,
  };
  return { facts: [fact], placeholders: [] };
}
const ADA_FACTS = facts("residence", "Vancouver, Canada");
const BOB_FACTS = facts("residence", "Berlin, Germany");

/**
 * The server: one active user; GET /profile, /facts and /settings answer for whoever is active
 * when the request arrives. Ada's answer at once, Bob's are held until the test releases them.
 */
function server() {
  const state: UsersResponse = { users: [ADA, BOB], active_user_id: ADA.id };
  const bob = {
    profile: Promise.withResolvers<Reply>(),
    facts: Promise.withResolvers<Reply>(),
    settings: Promise.withResolvers<Reply>(),
  };
  const ada: Record<"profile" | "facts" | "settings", Reply | Promise<Reply>> = {
    profile: { body: ADA_PROFILE },
    facts: { body: ADA_FACTS },
    settings: { body: { ...SETTINGS_REVIEW, submission_mode: "testing" } },
  };
  const forActive = (what: keyof typeof ada) => () =>
    state.active_user_id === ADA.id ? ada[what] : bob[what].promise;
  const { calls, fetchMock } = mockApi({
    "GET /users": () => ({ body: state }),
    "PUT /users/active": (call) => {
      state.active_user_id = (call.body as { user_id: string }).user_id;
      return { body: state };
    },
    "GET /profile": forActive("profile"),
    "GET /facts": forActive("facts"),
    "GET /settings": forActive("settings"),
    "PUT /profile": (call) => ({ body: { ...BOB_PROFILE, profile: call.body } }),
  });
  return { state, ada, bob, calls, fetchMock };
}

const userSelect = () => screen.getByRole("combobox", { name: "User" }) as HTMLSelectElement;
const profilePuts = (calls: ApiCall[]) => calls.filter((c) => c.method === "PUT" && c.path === "/profile");
const profileGets = (calls: ApiCall[]) => calls.filter((c) => c.method === "GET" && c.path === "/profile");
const fullName = () =>
  within(screen.getByRole("region", { name: "Contact & basics" })).getByLabelText("Full name") as HTMLInputElement;

/** Between the switch and Bob's data: loading states only, nothing of Ada's, nothing to save or delete. */
function expectNothingOfAdasEditable() {
  expect(screen.getByLabelText("Loading your profile")).toBeTruthy();
  expect(screen.getByLabelText("Loading your facts")).toBeTruthy();
  expect(screen.queryByRole("form", { name: "Profile" })).toBeNull();
  expect(screen.queryByRole("region", { name: "Contact & basics" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Save profile" })).toBeNull();
  const factsRegion = screen.getByRole("region", { name: /^Facts/ });
  expect(within(factsRegion).queryByRole("button", { name: /^Edit |Delete/ })).toBeNull();
  expect((within(factsRegion).getByRole("button", { name: "Add fact" }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.queryByDisplayValue(/Ada Profile|ada@profile\.test|\/ada\/resume\.pdf/)).toBeNull();
  expect(screen.queryByText("Vancouver, Canada")).toBeNull();
}

describe("switching users", () => {
  it("shows none of the previous user's profile or facts, and saves nothing of theirs, until the new user's load", async () => {
    const api = server();
    const { client } = renderWithClient(
      <>
        <UserSwitcher />
        <ProfileWorkspace />
      </>
    );
    await waitFor(() => expect(fullName().value).toBe("Ada Profile"));
    expect(screen.getByText("Vancouver, Canada")).toBeTruthy();

    // A refetch of Ada's profile is still in flight when the switch happens.
    const staleAda = Promise.withResolvers<Reply>();
    api.ada.profile = staleAda.promise;
    void client.invalidateQueries({ queryKey: ["profile"] });
    await waitFor(() => expect(profileGets(api.calls)).toHaveLength(2));

    await userEvent.selectOptions(userSelect(), BOB.id);
    expect(await screen.findByText("Switched to Bob Example")).toBeTruthy();
    // Bob's profile is being fetched (and held).
    await waitFor(() => expect(profileGets(api.calls)).toHaveLength(3));
    expectNothingOfAdasEditable();

    // Ada's late answer lands nowhere.
    await act(async () => staleAda.resolve({ body: ADA_PROFILE }));
    expectNothingOfAdasEditable();

    await act(async () => {
      api.bob.profile.resolve({ body: BOB_PROFILE });
      api.bob.facts.resolve({ body: BOB_FACTS });
    });
    await waitFor(() => expect(fullName().value).toBe("Bob Profile"));
    expect(screen.getByText("Berlin, Germany")).toBeTruthy();
    expect(screen.queryByText("Vancouver, Canada")).toBeNull();
    expect(profilePuts(api.calls)).toHaveLength(0);

    // Saving now sends Bob's profile with the edit, never Ada's.
    await userEvent.clear(fullName());
    await userEvent.type(fullName(), "Bob Edited");
    await userEvent.click(screen.getByRole("button", { name: "Save profile" }));
    await waitFor(() => expect(profilePuts(api.calls)).toHaveLength(1));
    expect(profilePuts(api.calls)[0].body).toMatchObject({
      full_name: "Bob Edited",
      email: "bob@profile.test",
      resume_path: "/bob/resume.pdf",
    });
  });

  it("drops unsaved edits and the previous user's data when the switch was made in another tab", async () => {
    const api = server();
    const { client } = renderWithClient(
      <>
        <UserSwitcher />
        <ProfileWorkspace />
      </>
    );
    await waitFor(() => expect(fullName().value).toBe("Ada Profile"));
    await userEvent.clear(fullName());
    await userEvent.type(fullName(), "Ada Draft");

    api.state.active_user_id = BOB.id;
    await act(() => client.refetchQueries({ queryKey: USERS_KEY }));
    expect(await screen.findByText("Now acting for Bob Example")).toBeTruthy();

    expectNothingOfAdasEditable();
    expect(screen.queryByDisplayValue("Ada Draft")).toBeNull();

    await act(async () => {
      api.bob.profile.resolve({ body: BOB_PROFILE });
      api.bob.facts.resolve({ body: BOB_FACTS });
    });
    await waitFor(() => expect(fullName().value).toBe("Bob Profile"));
    expect(screen.queryByDisplayValue("Ada Draft")).toBeNull();
    expect((screen.getByRole("button", { name: "Save profile" }) as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText("Berlin, Germany")).toBeTruthy();
    expect(profilePuts(api.calls)).toHaveLength(0);
  });

  it("never shows the previous user's submission mode as the new user's", async () => {
    const api = server();
    renderWithClient(
      <>
        <UserSwitcher />
        <SubmissionModeControl />
      </>
    );
    const testing = () => screen.getByRole("radio", { name: "Testing" }) as HTMLInputElement;
    const review = () => screen.getByRole("radio", { name: "Review" }) as HTMLInputElement;
    await waitFor(() => expect(testing().checked).toBe(true));

    await userEvent.selectOptions(userSelect(), BOB.id);
    expect(await screen.findByText("Switched to Bob Example")).toBeTruthy();

    // Unknown until Bob's settings arrive: nothing checked, nothing to click.
    expect(testing().checked).toBe(false);
    expect(review().checked).toBe(false);
    expect(testing().disabled).toBe(true);

    await act(async () => api.bob.settings.resolve({ body: SETTINGS_REVIEW }));
    await waitFor(() => expect(review().checked).toBe(true));
    expect(testing().checked).toBe(false);
    expect(api.calls.some((c) => c.method === "PUT" && c.path.startsWith("/settings"))).toBe(false);
  });
});
