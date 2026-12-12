import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { ProfileForm } from "@/components/profile/profile-form";
import type { Profile, ProfileResponse } from "@/lib/types";
import { mockApi, renderWithClient, type ApiCall } from "@/test/render";

const PROFILE: Profile = {
  full_name: "Ada Example",
  email: "ada@example.com",
  phone: "+1 555 0100",
  location: "Vancouver, BC",
  linkedin_url: "https://www.linkedin.com/in/ada",
  github_url: null,
  portfolio_url: null,
  resume_path: "/Users/ada/resume.pdf",
  years_of_experience: 7,
  skills: ["Python", "Kubernetes"],
  work_experience: [
    {
      title: "Engineer",
      company: "Acme",
      location: "Remote",
      duration: "2020 – Present",
      use_in_custom_prompts: true,
      summary: "Built the billing platform.",
    },
  ],
  education: [
    {
      school: "UBC",
      degree_type: "BSc",
      discipline: "Computer Science",
      start_month: "09",
      start_year: "2012",
      end_month: "05",
      end_year: "2016",
      gpa: "",
    },
  ],
  bio: "Backend engineer.",
  cover_letter_filename: "cover_letter.pdf",
};

const RESPONSE: ProfileResponse = { profile: PROFILE, cover_letter_prompt: "Keep it short.\n", db_in_sync: true };

const puts = (calls: ApiCall[]) => calls.filter((c) => c.method === "PUT" && c.path === "/profile");
const saveButton = () => screen.getByRole("button", { name: "Save profile" }) as HTMLButtonElement;
const contact = () => screen.getByRole("region", { name: "Contact & basics" });

async function loaded() {
  await waitFor(() => expect((within(contact()).getByLabelText("Full name") as HTMLInputElement).value).not.toBe(""));
}

describe("ProfileForm", () => {
  it("shows the saved profile, with Save off until something changes", async () => {
    mockApi({ "GET /profile": { body: RESPONSE } });
    renderWithClient(<ProfileForm />);
    await loaded();

    const c = contact();
    expect((within(c).getByLabelText("Email") as HTMLInputElement).value).toBe("ada@example.com");
    expect((within(c).getByLabelText("GitHub URL") as HTMLInputElement).value).toBe("");
    expect((within(c).getByLabelText("Years of experience") as HTMLInputElement).value).toBe("7");
    expect((within(c).getByLabelText("Skills") as HTMLTextAreaElement).value).toBe("Python\nKubernetes");
    const role = screen.getByRole("group", { name: "Role 1" });
    expect((within(role).getByLabelText("Company") as HTMLInputElement).value).toBe("Acme");
    expect((within(role).getByLabelText("Use in cover letters and prompts") as HTMLInputElement).checked).toBe(true);
    expect((screen.getByLabelText("Cover letter prompt") as HTMLTextAreaElement).value).toBe("Keep it short.\n");
    expect(saveButton().disabled).toBe(true);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("sends the whole profile with the edit, then shows the saved copy", async () => {
    const saved = { ...RESPONSE, profile: { ...PROFILE, full_name: "Ada Lovelace" } };
    const { calls } = mockApi({ "GET /profile": { body: RESPONSE }, "PUT /profile": { body: saved } });
    renderWithClient(<ProfileForm />);
    await loaded();

    const name = within(contact()).getByLabelText("Full name");
    await userEvent.clear(name);
    await userEvent.type(name, "Ada Lovelace");
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    await userEvent.click(saveButton());

    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ ...PROFILE, full_name: "Ada Lovelace", cover_letter_prompt: "Keep it short.\n" });
    expect(await screen.findByText("Profile saved")).toBeTruthy();
    await waitFor(() => expect(saveButton().disabled).toBe(true));
    expect(screen.getByText("No unsaved changes")).toBeTruthy();
    expect((within(contact()).getByLabelText("Full name") as HTMLInputElement).value).toBe("Ada Lovelace");
  });

  it("adds a role used in prompts by default", async () => {
    const { calls } = mockApi({ "GET /profile": { body: RESPONSE }, "PUT /profile": { body: RESPONSE } });
    renderWithClient(<ProfileForm />);
    await loaded();

    await userEvent.click(screen.getByRole("button", { name: "Add role" }));
    const role = screen.getByRole("group", { name: "Role 2" });
    await userEvent.type(within(role).getByLabelText("Title"), "Intern");
    await userEvent.type(within(role).getByLabelText("Company"), "Globex");
    await userEvent.type(within(role).getByLabelText("Duration"), "Summer 2019");
    await userEvent.click(saveButton());

    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect((puts(calls)[0].body as Profile).work_experience).toEqual([
      PROFILE.work_experience[0],
      {
        title: "Intern",
        company: "Globex",
        location: "",
        duration: "Summer 2019",
        use_in_custom_prompts: true,
        summary: "",
      },
    ]);
  });

  it("removes an education entry and sends skills split on lines and commas", async () => {
    const { calls } = mockApi({ "GET /profile": { body: RESPONSE }, "PUT /profile": { body: RESPONSE } });
    renderWithClient(<ProfileForm />);
    await loaded();

    await userEvent.click(screen.getByRole("button", { name: "Remove education 1" }));
    expect(screen.queryByRole("group", { name: "Education 1" })).toBeNull();
    const skills = within(contact()).getByLabelText("Skills");
    await userEvent.type(skills, "\nGo, Rust\n\n");
    await userEvent.click(saveButton());

    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toMatchObject({ education: [], skills: ["Python", "Kubernetes", "Go", "Rust"] });
  });

  it("discards edits", async () => {
    mockApi({ "GET /profile": { body: RESPONSE } });
    renderWithClient(<ProfileForm />);
    await loaded();

    await userEvent.type(within(contact()).getByLabelText("Phone"), "9");
    await userEvent.click(screen.getByRole("button", { name: "Discard" }));

    expect((within(contact()).getByLabelText("Phone") as HTMLInputElement).value).toBe("+1 555 0100");
    expect(saveButton().disabled).toBe(true);
  });

  it("says the database copy is stale and lets Save update it unchanged", async () => {
    const { calls } = mockApi({
      "GET /profile": { body: { ...RESPONSE, db_in_sync: false } },
      "PUT /profile": { body: RESPONSE },
    });
    renderWithClient(<ProfileForm />);
    await loaded();

    expect(screen.getByRole("status").textContent).toMatch(/The copy runs read is out of date/);
    expect(saveButton().disabled).toBe(false);
    await userEvent.click(saveButton());

    await waitFor(() => expect(puts(calls)).toHaveLength(1));
    expect(puts(calls)[0].body).toEqual({ ...PROFILE, cover_letter_prompt: "Keep it short.\n" });
    await waitFor(() => expect(screen.queryByText(/The copy runs read is out of date/)).toBeNull());
  });

  it("shows the server's rejection inline and keeps the draft", async () => {
    mockApi({
      "GET /profile": { body: RESPONSE },
      "PUT /profile": {
        status: 422,
        body: { detail: { code: "invalid_profile", message: "resume_path: no such file" } },
      },
    });
    renderWithClient(<ProfileForm />);
    await loaded();

    const resume = within(contact()).getByLabelText("Resume path");
    await userEvent.clear(resume);
    await userEvent.type(resume, "/tmp/missing.pdf");
    await userEvent.click(saveButton());

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Couldn't save your profile")).toBeTruthy();
    expect(within(alert).getByText("resume_path: no such file")).toBeTruthy();
    expect(within(alert).getByText("invalid_profile")).toBeTruthy();
    expect((within(contact()).getByLabelText("Resume path") as HTMLInputElement).value).toBe("/tmp/missing.pdf");
    expect(screen.getByText("Unsaved changes")).toBeTruthy();
    expect(screen.queryByText("Profile saved")).toBeNull();
  });

  it("asks for a first profile when the file has none", async () => {
    mockApi({ "GET /profile": { body: { profile: null, cover_letter_prompt: "", db_in_sync: false } } });
    renderWithClient(<ProfileForm />);

    expect((await screen.findByRole("status")).textContent).toBe("No profile yet. Fill this in and save.");
    expect((within(contact()).getByLabelText("Full name") as HTMLInputElement).value).toBe("");
    expect((screen.getByLabelText("Cover letter file name") as HTMLInputElement).value).toBe("cover_letter.pdf");
    expect(screen.getByText("No roles yet.")).toBeTruthy();
  });

  it("says why the profile couldn't load and retries", async () => {
    let fail = true;
    mockApi({
      "GET /profile": () =>
        fail
          ? {
              status: 409,
              body: { detail: { code: "facts_file_invalid", message: "config/personal.yaml: profile must be a mapping." } },
            }
          : { body: RESPONSE },
    });
    renderWithClient(<ProfileForm />);

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Couldn't load your profile")).toBeTruthy();
    expect(within(alert).getByText("config/personal.yaml: profile must be a mapping.")).toBeTruthy();

    fail = false;
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    await loaded();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});
