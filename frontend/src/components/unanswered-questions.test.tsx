import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { UnansweredQuestions } from "@/components/unanswered-questions";
import type { Artifact, NewFact, UnresolvedQuestion } from "@/lib/types";
import { router } from "@/test/navigation";
import { mockApi, renderWithClient, SETTINGS_REVIEW, type ApiCall } from "@/test/render";

const RUN = "run-1";
const HEADING = "Questions YahBah couldn't answer";
const FAILED = "Couldn't load the unanswered questions.";
const DE_LABEL = "Are you authorized to work in Germany?";

function plan(id: string, created_at: string, stage = "map_answers"): Artifact {
  return {
    id,
    artifact_type: "answer_plan",
    path: `artifacts/${RUN}/answer_plan_${stage}_1-1.json`,
    metadata: { stage, review_round: null },
    created_at,
  };
}

const ARTIFACT = plan("p1", "2026-10-20T10:00:00Z");
const download = (a: Artifact) => `GET /runs/${RUN}/artifacts/${a.id}/download`;

function question(over: Partial<UnresolvedQuestion>): UnresolvedQuestion {
  return {
    key: "q",
    label: "Question",
    type: "radio",
    required: true,
    status: "missing_fact",
    reason: "No stored fact covers this.",
    requested_info: "",
    fact_template: "",
    options: [],
    ...over,
  };
}

const TEMPLATE = "- id: work_authorization_de\n  kind: work_authorization_de\n  value: ''\n  description: Whether you may work in Germany\n  jurisdiction: DE\n";

const GERMANY = question({
  key: "auth_de",
  label: DE_LABEL,
  status: "missing_fact",
  reason: "No stored fact covers work authorization in Germany.",
  requested_info: "Whether you may work in Germany",
  fact_template: TEMPLATE,
});

const RESIDENCE = question({
  key: "city",
  label: "Where do you live?",
  type: "text",
  status: "unsupported",
  reason: "The cited fact is about another city.",
  requested_info: "The city you live in now",
});

const UNRESOLVED: UnresolvedQuestion[] = [
  GERMANY,
  question({
    key: "team",
    label: "Which team?",
    type: "text",
    status: "needs_clarification",
    reason: "The question doesn't say which team it means.",
    requested_info: "The team you'd join",
  }),
  RESIDENCE,
  question({ key: "start", label: "Start date", type: "date", status: "invalid_value", reason: "A date must come from a stored date." }),
  question({ key: "hobby", label: "Favourite hobby", required: false, reason: "Optional and unanswered." }),
];

const body = (unresolved: unknown[], fields: unknown[] = []) => ({
  stage: "map_answers",
  review_round: null,
  fields,
  unresolved,
  placeholders: [],
  calls: [],
});

const EXPECTED_DE: NewFact = {
  id: "work_authorization_de",
  kind: "work_authorization_de",
  data_type: "boolean",
  value: true,
  description: "Whether you may work in Germany",
  aliases: [],
  examples: [],
  jurisdiction: "DE",
  applies_to: "",
  sensitivity: "legal",
  guidance: "",
  replaces: null,
};

const posts = (calls: ApiCall[]) => calls.filter((c) => c.method === "POST");
const form = (label: string) => screen.findByRole("form", { name: `Answer: ${label}` });
const saveButton = (f: HTMLElement) => within(f).getByRole("button", { name: "Save fact" }) as HTMLButtonElement;

describe("UnansweredQuestions", () => {
  it("lists each required question with a form for missing and unsupported facts, and no YAML template", async () => {
    mockApi({ [download(ARTIFACT)]: { body: body(UNRESOLVED) }, "GET /settings": { body: SETTINGS_REVIEW } });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry />);

    expect(await screen.findByText(DE_LABEL)).toBeTruthy();
    expect(screen.getByRole("heading", { name: HEADING })).toBeTruthy();
    expect(screen.getByText("Answer them here. Each answer is saved to your facts as verified by you.")).toBeTruthy();
    expect(screen.getByText("No stored fact")).toBeTruthy();
    expect(screen.getByText("Unclear question")).toBeTruthy();
    expect(screen.getByText("Couldn't be backed by your facts")).toBeTruthy();
    expect(screen.getByText("No valid answer for this field")).toBeTruthy();
    expect(screen.getByText("No stored fact covers work authorization in Germany.")).toBeTruthy();

    // missing_fact and unsupported rows open a form; the others offer one
    expect(screen.getAllByRole("form").map((f) => f.getAttribute("aria-label"))).toEqual([
      `Answer: ${DE_LABEL}`,
      "Answer: Where do you live?",
    ]);
    expect(screen.getAllByRole("button", { name: "Add a fact for this" })).toHaveLength(2);
    expect(within(await form(DE_LABEL)).getByText("What to give: Whether you may work in Germany")).toBeTruthy();
    expect(screen.getByText("Needed: The team you'd join")).toBeTruthy(); // closed row: said in the row
    expect(screen.queryByLabelText(/^Fact template for/)).toBeNull();
    expect(screen.queryByText(/Add the facts to/)).toBeNull();
    expect(screen.queryByText("Favourite hobby")).toBeNull(); // optional: left blank, doesn't block
    expect(
      screen.getByText(/^Answers are saved to/).textContent
    ).toBe("Answers are saved to your personal.yaml straight away. This run stays as it was; a retry starts a new one.");

    await userEvent.click(screen.getAllByRole("button", { name: "Add a fact for this" })[0]);
    expect(await form("Which team?")).toBeTruthy();
  });

  it("saves a yes answer as a verified fact and marks the row saved", async () => {
    const { calls } = mockApi({
      [download(ARTIFACT)]: { body: body(UNRESOLVED) },
      "GET /settings": { body: SETTINGS_REVIEW },
      "POST /facts": { status: 201, body: { id: "work_authorization_de", replaced: null } },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry />);

    const f = await form(DE_LABEL);
    expect(saveButton(f).disabled).toBe(true); // nothing answered yet
    await userEvent.click(within(f).getByRole("radio", { name: "Yes" }));
    expect(saveButton(f).disabled).toBe(false);
    await userEvent.click(saveButton(f));

    const status = await screen.findByRole("status");
    expect(status.textContent).toBe("Saved to your personal.yaml as work_authorization_de.");
    expect(screen.queryByRole("form", { name: `Answer: ${DE_LABEL}` })).toBeNull();
    expect(screen.getByText("Saved")).toBeTruthy();
    expect(posts(calls).map((c) => c.body)).toEqual([EXPECTED_DE]);
  });

  it("reopens a saved answer with what was typed and saves the edit over the same fact", async () => {
    const { calls } = mockApi({
      [download(ARTIFACT)]: { body: body(UNRESOLVED) },
      "GET /settings": { body: SETTINGS_REVIEW },
      "POST /facts": (() => {
        let n = 0;
        return () =>
          n++ === 0
            ? { status: 201, body: { id: "work_authorization_de", replaced: null } }
            : { status: 201, body: { id: "work_authorization_de", replaced: "work_authorization_de" } };
      })(),
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry />);

    const f = await form(DE_LABEL);
    await userEvent.click(within(f).getByRole("radio", { name: "Yes" }));
    await userEvent.click(saveButton(f));
    await screen.findByRole("status");

    await userEvent.click(screen.getByRole("button", { name: "Edit answer" }));
    const again = await form(DE_LABEL);
    expect((within(again).getByRole("radio", { name: "Yes" }) as HTMLInputElement).checked).toBe(true);
    await userEvent.click(within(again).getByRole("radio", { name: "No" }));
    await userEvent.click(saveButton(again));

    expect((await screen.findByRole("status")).textContent).toBe(
      "Saved to your personal.yaml as work_authorization_de, replacing work_authorization_de."
    );
    expect(posts(calls).map((c) => c.body)).toEqual([
      EXPECTED_DE,
      { ...EXPECTED_DE, value: false, replaces: "work_authorization_de" },
    ]);
  });

  it("keeps Save disabled until the question is answered", async () => {
    mockApi({ [download(ARTIFACT)]: { body: body(UNRESOLVED) } });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form("Where do you live?");
    expect(saveButton(f).disabled).toBe(true);
    await userEvent.type(within(f).getByLabelText("Your answer"), "   ");
    expect(saveButton(f).disabled).toBe(true);
  });

  it("sends No to a yes/no question as false", async () => {
    const q = question({ key: "q1", label: "Do you require visa sponsorship?", options: ["Yes", "No"] });
    const { calls } = mockApi({
      [download(ARTIFACT)]: { body: body([q]) },
      "POST /facts": { status: 201, body: { id: "do_you_require_visa_sponsorship", replaced: null } },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form("Do you require visa sponsorship?");
    await userEvent.click(within(f).getByRole("radio", { name: "No" }));
    await userEvent.click(saveButton(f));

    await screen.findByRole("status");
    expect(posts(calls)[0].body).toMatchObject({
      id: "do_you_require_visa_sponsorship",
      value: false,
      data_type: "boolean",
      sensitivity: "legal",
    });
  });

  it("offers the conflicting YAML facts as replacements on an unsupported row, and explains the profile ones", async () => {
    const { calls } = mockApi({
      [download(ARTIFACT)]: {
        body: body([RESIDENCE], [{ key: "city", value: "", fact_ids: ["residence", "profile.location"] }]),
      },
      "POST /facts": { status: 201, body: { id: "residence_now", replaced: "residence" } },
    });
    const { client } = renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form("Where do you live?");
    const replaces = within(f).getByRole("combobox", { name: "Replaces" });
    expect(within(replaces).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Nothing (add a new fact)",
      "residence",
    ]);
    expect(within(f).getByText(/It also looked at your profile's location;/)).toBeTruthy();
    expect(within(f).getByRole("link", { name: "Profile page" }).getAttribute("href")).toBe("/profile");

    await userEvent.type(within(f).getByLabelText("Your answer"), "Vancouver");
    await userEvent.selectOptions(replaces, "residence");
    await userEvent.clear(within(f).getByLabelText("Id"));
    await userEvent.type(within(f).getByLabelText("Id"), "residence_now");
    await userEvent.click(saveButton(f));

    expect((await screen.findByRole("status")).textContent).toBe(
      "Saved to your personal.yaml as residence_now, replacing residence."
    );
    expect(posts(calls)[0].body).toMatchObject({ id: "residence_now", value: "Vancouver", replaces: "residence" });
    // the answer went to POST /facts only
    expect(JSON.stringify(client.getQueryCache().getAll().map((q) => q.state.data))).not.toContain("Vancouver");
  });

  it("has no Replaces select on a missing_fact row, and no form on a file row", async () => {
    const resume = question({ key: "cv", label: "Resume", type: "file", status: "missing_fact" });
    mockApi({
      [download(ARTIFACT)]: {
        body: body([GERMANY, resume], [{ key: "auth_de", fact_ids: ["work_authorization_ca"] }]),
      },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form(DE_LABEL);
    expect(within(f).queryByRole("combobox", { name: "Replaces" })).toBeNull();
    expect(screen.getByText("Resume")).toBeTruthy();
    expect(screen.queryByRole("form", { name: "Answer: Resume" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Add a fact for this" })).toBeNull();
  });

  it("offers to replace the fact on 409 fact_exists, resending with replaces", async () => {
    let attempt = 0;
    const { calls } = mockApi({
      [download(ARTIFACT)]: { body: body([GERMANY]) },
      "POST /facts": () =>
        ++attempt === 1
          ? {
              status: 409,
              body: {
                detail: {
                  code: "fact_exists",
                  message: "A fact with id 'work_authorization_de' already exists; send replaces: 'work_authorization_de' to replace it.",
                },
              },
            }
          : { status: 201, body: { id: "work_authorization_de", replaced: "work_authorization_de" } },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form(DE_LABEL);
    await userEvent.click(within(f).getByRole("radio", { name: "Yes" }));
    await userEvent.click(saveButton(f));

    const alert = await within(f).findByRole("alert");
    expect(alert.textContent).toContain("Couldn't save this fact");
    expect(alert.textContent).toContain("fact_exists");
    await userEvent.click(within(f).getByRole("button", { name: "Replace work_authorization_de" }));

    expect((await screen.findByRole("status")).textContent).toBe(
      "Saved to your personal.yaml as work_authorization_de, replacing work_authorization_de."
    );
    expect(posts(calls).map((c) => c.body)).toEqual([EXPECTED_DE, { ...EXPECTED_DE, replaces: "work_authorization_de" }]);
  });

  it("shows a 422 invalid_fact inline and keeps what was typed", async () => {
    mockApi({
      [download(ARTIFACT)]: { body: body([RESIDENCE]) },
      "POST /facts": {
        status: 422,
        body: { detail: { code: "invalid_fact", message: "id: must be snake_case" } },
      },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form("Where do you live?");
    await userEvent.type(within(f).getByLabelText("Your answer"), "Vancouver");
    await userEvent.click(saveButton(f));

    const alert = await within(f).findByRole("alert");
    expect(alert.textContent).toContain("id: must be snake_case");
    expect(alert.textContent).toContain("invalid_fact");
    expect((within(f).getByLabelText("Your answer") as HTMLTextAreaElement).value).toBe("Vancouver");
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows a network failure inline", async () => {
    const { fetchMock } = mockApi({ [download(ARTIFACT)]: { body: body([RESIDENCE]) } });
    const mocked = fetchMock.getMockImplementation()!;
    fetchMock.mockImplementation(async (input, init) => {
      if (String(input).endsWith("/facts")) throw new TypeError("Failed to fetch");
      return mocked(input, init);
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form("Where do you live?");
    await userEvent.type(within(f).getByLabelText("Your answer"), "Vancouver");
    await userEvent.click(saveButton(f));

    const alert = await within(f).findByRole("alert");
    expect(alert.textContent).toContain("Can't reach the YahBah API. Is it running?");
    expect((within(f).getByLabelText("Your answer") as HTMLTextAreaElement).value).toBe("Vancouver");
  });

  it("saves, then retries with the answers after confirming, and opens the new run", async () => {
    const { calls } = mockApi({
      [download(ARTIFACT)]: { body: body([GERMANY]) },
      "GET /settings": { body: SETTINGS_REVIEW },
      "POST /facts": { status: 201, body: { id: "work_authorization_de", replaced: null } },
      [`POST /runs/${RUN}/retry`]: { body: { success: true, message: "Retry started", run_id: "new-run" } },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry />);

    const f = await form(DE_LABEL);
    expect(screen.getByRole("button", { name: "Retry anyway" })).toBeTruthy();
    await userEvent.click(within(f).getByRole("radio", { name: "Yes" }));
    await userEvent.click(saveButton(f));
    await screen.findByRole("status");

    await userEvent.click(screen.getByRole("button", { name: "Retry with these answers" }));
    expect(await screen.findByText("Start a new run in Review mode?")).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Start new run" }));

    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/applications/new-run"));
    expect(posts(calls).map((c) => c.path)).toEqual(["/facts", `/runs/${RUN}/retry`]);
  });

  it("warns how many questions are still unanswered before retrying anyway", async () => {
    const { calls } = mockApi({
      [download(ARTIFACT)]: { body: body(UNRESOLVED) },
      "GET /settings": { body: SETTINGS_REVIEW },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry />);

    await userEvent.click(await screen.findByRole("button", { name: "Retry anyway" }));
    const confirm = await screen.findByText(/still have no answer/);
    expect(confirm.textContent).toContain("4 questions still have no answer; the new run will probably stop there again.");
    await waitFor(() => expect(confirm.textContent).toContain("Start a new run in Review mode?"));

    await userEvent.click(screen.getByRole("button", { name: "Never mind" }));
    expect(screen.getByRole("button", { name: "Retry anyway" })).toBeTruthy();
    expect(posts(calls)).toHaveLength(0);
  });

  it("offers no retry when the run can't be retried, but still takes answers", async () => {
    mockApi({ [download(ARTIFACT)]: { body: body(UNRESOLVED) } });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    expect(await form(DE_LABEL)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^Retry/ })).toBeNull();
  });

  it("shows a refused retry inline, with a link to the active run", async () => {
    mockApi({
      [download(ARTIFACT)]: { body: body([GERMANY]) },
      "GET /settings": { body: SETTINGS_REVIEW },
      [`POST /runs/${RUN}/retry`]: {
        status: 409,
        body: { detail: { code: "run_in_flight", message: "This job already has an active run.", run_id: "run-2" } },
      },
    });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry />);

    await userEvent.click(await screen.findByRole("button", { name: "Retry anyway" }));
    await userEvent.click(screen.getByRole("button", { name: "Start new run" }));

    const alert = await screen.findByRole("alert");
    expect(alert.textContent).toContain("The retry didn't start");
    expect(alert.textContent).toContain("This job already has an active run.");
    expect(within(alert).getByRole("link", { name: "See the active run" }).getAttribute("href")).toBe(
      "/applications/run-2"
    );
    expect(router.push).not.toHaveBeenCalled();
  });

  it("renders text inputs for an older artifact without fields or options", async () => {
    const old = {
      key: "city",
      label: "Current city",
      type: "text",
      required: true,
      status: "missing_fact",
      reason: "No stored fact covers this.",
      requested_info: "",
      fact_template: "",
    };
    mockApi({ [download(ARTIFACT)]: { body: { stage: "map_answers", review_round: null, unresolved: [old] } } });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    const f = await form("Current city");
    expect(within(f).getByLabelText("Your answer").tagName).toBe("TEXTAREA");
    expect(within(f).queryByRole("radio")).toBeNull();
  });

  it("reads the newest answer_plan", async () => {
    const older = plan("p1", "2026-10-20T10:00:00Z");
    const newer = plan("p2", "2026-10-20T10:05:00Z", "fill");
    const { calls } = mockApi({
      [download(older)]: { body: body([question({ label: "Old question" })]) },
      [download(newer)]: { body: body([question({ label: "New question" })]) },
    });
    renderWithClient(<UnansweredQuestions artifacts={[newer, older]} runId={RUN} canRetry={false} />);

    expect(await screen.findByText("New question", { selector: "p" })).toBeTruthy();
    expect(screen.queryByText("Old question")).toBeNull();
    expect(calls.map((c) => c.path)).toEqual([`/runs/${RUN}/artifacts/p2/download`]);
  });

  it("says it couldn't load when the download fails", async () => {
    mockApi({ [download(ARTIFACT)]: { status: 500, body: { detail: "boom" } } });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    expect(await screen.findByText(FAILED)).toBeTruthy();
  });

  it("says it couldn't load when the run has no answer_plan", () => {
    const { calls } = mockApi({});
    renderWithClient(<UnansweredQuestions artifacts={[]} runId={RUN} canRetry={false} />);

    expect(screen.getByText(FAILED)).toBeTruthy();
    expect(calls).toHaveLength(0);
  });

  it("shows a skeleton, not a failure, while the artifact list loads", () => {
    mockApi({});
    renderWithClient(<UnansweredQuestions artifacts={undefined} runId={RUN} canRetry={false} />);

    expect(screen.getByRole("heading", { name: HEADING }).closest("section")?.getAttribute("aria-busy")).toBe("true");
    expect(screen.queryByText(FAILED)).toBeNull();
  });

  it("renders nothing when no required question is unresolved", async () => {
    const { calls } = mockApi({ [download(ARTIFACT)]: { body: body([question({ required: false })]) } });
    renderWithClient(<UnansweredQuestions artifacts={[ARTIFACT]} runId={RUN} canRetry={false} />);

    await waitFor(() => expect(calls).toHaveLength(1));
    await waitFor(() => expect(screen.queryByRole("heading", { name: HEADING })).toBeNull());
    expect(screen.queryByText(FAILED)).toBeNull();
  });
});
