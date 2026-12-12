import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { editorDraft, toFactUpdate } from "@/components/profile/fact-editor";
import { FactsSection } from "@/components/profile/facts-section";
import type { FactList, FactRecord } from "@/lib/types";
import { mockApi, renderWithClient, type ApiCall } from "@/test/render";

function fact(over: Partial<FactRecord> & Pick<FactRecord, "id" | "value">): FactRecord {
  return {
    kind: over.id,
    data_type: "text",
    description: `Your ${over.id}`,
    aliases: [],
    examples: [],
    guidance: "",
    jurisdiction: null,
    applies_to: "",
    source: "applicant_verified",
    sensitivity: "normal",
    placeholder: false,
    ...over,
  };
}

const RESIDENCE = fact({
  id: "residence",
  value: "Vancouver, Canada",
  description: "Where you live now",
  aliases: ["city of residence"],
});
const WORK_AUTH = fact({
  id: "work_authorization_ca",
  kind: "work_authorization",
  data_type: "boolean",
  value: true,
  jurisdiction: "CA",
  sensitivity: "legal",
  guidance: "Does not imply citizenship",
});
const LANGUAGES = fact({ id: "languages", data_type: "list", value: ["English", "French"] });
const POSTAL = fact({ id: "postal_code", value: "", placeholder: true });

const LIST: FactList = {
  facts: [RESIDENCE, WORK_AUTH, LANGUAGES, POSTAL],
  placeholders: ["postal_code"],
};

const gets = (calls: ApiCall[]) => calls.filter((c) => c.method === "GET" && c.path === "/facts");
const rows = () => (screen.getAllByRole("row") as HTMLTableRowElement[]).slice(1);
const findRow = (id: string) =>
  (screen.queryAllByRole("row") as HTMLTableRowElement[]).find((r) => r.cells[0]?.textContent === id);
const row = (id: string) => {
  const found = findRow(id);
  if (!found) throw new Error(`no row for ${id}`);
  return found;
};

describe("FactsSection", () => {
  it("lists every fact with its value in words", async () => {
    mockApi({ "GET /facts": { body: LIST } });
    renderWithClient(<FactsSection />);

    await screen.findByRole("table");
    expect(rows()).toHaveLength(4);
    expect(within(row("residence")).getByText("Vancouver, Canada")).toBeTruthy();
    expect(within(row("work_authorization_ca")).getByText("Yes")).toBeTruthy();
    expect(within(row("work_authorization_ca")).getByText("CA")).toBeTruthy();
    expect(within(row("work_authorization_ca")).getByText("Legal")).toBeTruthy();
    expect(within(row("languages")).getByText("English, French")).toBeTruthy();
    expect(within(row("residence")).getByText("—")).toBeTruthy();
    expect(within(row("postal_code")).getByText("Placeholder")).toBeTruthy();
    expect(within(row("postal_code")).getByText("Ignored until you give it a real value")).toBeTruthy();
    expect(within(row("residence")).queryByText("Placeholder")).toBeNull();
  });

  it("filters by id, kind or text", async () => {
    mockApi({ "GET /facts": { body: LIST } });
    renderWithClient(<FactsSection />);
    await screen.findByRole("table");

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter facts" }), "FRENCH");
    expect(rows().map((r) => r.cells[0].textContent)).toEqual(["languages"]);

    await userEvent.clear(screen.getByRole("searchbox", { name: "Filter facts" }));
    await userEvent.type(screen.getByRole("searchbox", { name: "Filter facts" }), "work_auth");
    expect(rows().map((r) => r.cells[0].textContent)).toEqual(["work_authorization_ca"]);

    await userEvent.type(screen.getByRole("searchbox", { name: "Filter facts" }), "zzz");
    expect(screen.queryByRole("table")).toBeNull();
    expect(screen.getByText(/No facts match/)).toBeTruthy();
  });

  it("edits a fact in place and refetches the list", async () => {
    let current = LIST;
    const { calls } = mockApi({
      "GET /facts": () => ({ body: current }),
      "PUT /facts/residence": ({ body }) => {
        current = { ...LIST, facts: [{ ...RESIDENCE, ...(body as FactRecord) }, WORK_AUTH, LANGUAGES, POSTAL] };
        return { body: { id: "residence", replaced: "residence" } };
      },
    });
    renderWithClient(<FactsSection />);
    await screen.findByRole("table");

    await userEvent.click(screen.getByRole("button", { name: "Edit residence" }));
    const editor = screen.getByRole("form", { name: "Edit fact residence" });
    expect((within(editor).getByLabelText("Id") as HTMLInputElement).value).toBe("residence");
    expect((within(editor).getByLabelText("Description") as HTMLTextAreaElement).value).toBe("Where you live now");
    expect((within(editor).getByLabelText("Aliases") as HTMLTextAreaElement).value).toBe("city of residence");
    expect(within(editor).getByText("Renaming keeps the fact in place")).toBeTruthy();
    const value = within(editor).getByLabelText("Value");
    expect((value as HTMLTextAreaElement).value).toBe("Vancouver, Canada");

    await userEvent.clear(value);
    await userEvent.type(value, "Toronto, Canada");
    await userEvent.click(within(editor).getByRole("button", { name: "Save fact" }));

    await waitFor(() => expect(screen.queryByRole("form")).toBeNull());
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      id: "residence",
      kind: "residence",
      data_type: "text",
      value: "Toronto, Canada",
      description: "Where you live now",
      aliases: ["city of residence"],
      examples: [],
      guidance: "",
      jurisdiction: null,
      applies_to: "",
      sensitivity: "normal",
    });
    expect(gets(calls)).toHaveLength(2);
    expect(within(row("residence")).getByText("Toronto, Canada")).toBeTruthy();
    expect(screen.getByText("Fact updated")).toBeTruthy();
  });

  it("edits a yes/no fact with radios", async () => {
    const { calls } = mockApi({
      "GET /facts": { body: LIST },
      "PUT /facts/work_authorization_ca": { body: { id: "work_authorization_ca", replaced: "work_authorization_ca" } },
    });
    renderWithClient(<FactsSection />);
    await screen.findByRole("table");

    await userEvent.click(screen.getByRole("button", { name: "Edit work_authorization_ca" }));
    const editor = screen.getByRole("form", { name: "Edit fact work_authorization_ca" });
    expect((within(editor).getByRole("radio", { name: "Yes" }) as HTMLInputElement).checked).toBe(true);
    await userEvent.click(within(editor).getByRole("radio", { name: "No" }));
    await userEvent.click(within(editor).getByRole("button", { name: "Save fact" }));

    await waitFor(() => expect(calls.some((c) => c.method === "PUT")).toBe(true));
    expect(calls.find((c) => c.method === "PUT")?.body).toMatchObject({
      value: false,
      jurisdiction: "CA",
      sensitivity: "legal",
      guidance: "Does not imply citizenship",
    });
  });

  it("deletes a fact after confirmation", async () => {
    let current = LIST;
    const { calls } = mockApi({
      "GET /facts": () => ({ body: current }),
      "DELETE /facts/languages": () => {
        current = { ...LIST, facts: [RESIDENCE, WORK_AUTH, POSTAL] };
        return { status: 204, body: undefined };
      },
    });
    renderWithClient(<FactsSection />);
    await screen.findByRole("table");

    await userEvent.click(screen.getByRole("button", { name: "Edit languages" }));
    const editor = screen.getByRole("form", { name: "Edit fact languages" });
    expect((within(editor).getByLabelText("Value") as HTMLTextAreaElement).value).toBe("English\nFrench");
    await userEvent.click(within(editor).getByRole("button", { name: "Delete" }));
    expect(within(editor).getByText(/from your personal.yaml\? New runs won't know it\./)).toBeTruthy();
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(within(editor).getByRole("button", { name: "Yes, delete" }));

    await waitFor(() => expect(findRow("languages")).toBeUndefined());
    expect(calls.filter((c) => c.method === "DELETE").map((c) => c.path)).toEqual(["/facts/languages"]);
    expect(gets(calls)).toHaveLength(2);
    expect(screen.queryByRole("form")).toBeNull();
    expect(screen.getByText("Fact deleted")).toBeTruthy();
  });

  it("backs out of a delete", async () => {
    const { calls } = mockApi({ "GET /facts": { body: LIST } });
    renderWithClient(<FactsSection />);
    await screen.findByRole("table");

    await userEvent.click(screen.getByRole("button", { name: "Edit languages" }));
    const editor = screen.getByRole("form", { name: "Edit fact languages" });
    await userEvent.click(within(editor).getByRole("button", { name: "Delete" }));
    await userEvent.click(within(editor).getByRole("button", { name: "Never mind" }));
    expect(within(editor).getByRole("button", { name: "Save fact" })).toBeTruthy();
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
  });

  it("adds a new fact with POST /facts", async () => {
    const { calls } = mockApi({
      "GET /facts": { body: LIST },
      "POST /facts": { status: 201, body: { id: "notice_period", replaced: null } },
    });
    renderWithClient(<FactsSection />);
    await screen.findByRole("table");

    await userEvent.click(screen.getByRole("button", { name: "Add fact" }));
    const editor = screen.getByRole("form", { name: "New fact" });
    const save = within(editor).getByRole("button", { name: "Add fact" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await userEvent.type(within(editor).getByLabelText("Id"), "notice_period");
    await userEvent.type(within(editor).getByLabelText("Kind"), "notice_period");
    await userEvent.type(within(editor).getByLabelText("Description"), "Your notice period");
    await userEvent.selectOptions(within(editor).getByLabelText("Type"), "number");
    await userEvent.type(within(editor).getByLabelText("Value"), "4");
    await userEvent.type(within(editor).getByLabelText("Examples"), "What is your notice period?\n");
    expect(save.disabled).toBe(false);
    await userEvent.click(save);

    await waitFor(() => expect(screen.queryByRole("form")).toBeNull());
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      id: "notice_period",
      kind: "notice_period",
      data_type: "number",
      value: 4,
      description: "Your notice period",
      aliases: [],
      examples: ["What is your notice period?"],
      guidance: "",
      jurisdiction: null,
      applies_to: "",
      sensitivity: "normal",
      replaces: null,
    });
    expect(gets(calls)).toHaveLength(2);
    expect(screen.getByText("Fact added")).toBeTruthy();
  });

  it("shows a rename collision inline and keeps the editor open", async () => {
    mockApi({
      "GET /facts": { body: LIST },
      "PUT /facts/residence": {
        status: 409,
        body: { detail: { code: "fact_exists", message: "A fact with id 'languages' already exists." } },
      },
    });
    renderWithClient(<FactsSection />);
    await screen.findByRole("table");

    await userEvent.click(screen.getByRole("button", { name: "Edit residence" }));
    const editor = screen.getByRole("form", { name: "Edit fact residence" });
    const id = within(editor).getByLabelText("Id");
    await userEvent.clear(id);
    await userEvent.type(id, "languages");
    await userEvent.click(within(editor).getByRole("button", { name: "Save fact" }));

    const alert = await within(editor).findByRole("alert");
    expect(within(alert).getByText("Couldn't save this fact")).toBeTruthy();
    expect(within(alert).getByText("A fact with id 'languages' already exists.")).toBeTruthy();
    expect(within(alert).getByText("fact_exists")).toBeTruthy();
    expect((within(editor).getByLabelText("Id") as HTMLInputElement).value).toBe("languages");
  });

  it("says what's wrong with the file when the list can't load", async () => {
    mockApi({
      "GET /facts": {
        status: 409,
        body: { detail: { code: "facts_file_invalid", message: "config/personal.yaml: facts[3] has no id." } },
      },
    });
    renderWithClient(<FactsSection />);

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Couldn't load your facts")).toBeTruthy();
    expect(within(alert).getByText("config/personal.yaml: facts[3] has no id.")).toBeTruthy();
    expect(screen.queryByRole("table")).toBeNull();
  });

  it("explains an empty list", async () => {
    mockApi({ "GET /facts": { body: { facts: [], placeholders: [] } } });
    renderWithClient(<FactsSection />);

    expect(await screen.findByText(/No facts yet\. Add one, or answer a needs_answer run's questions\./)).toBeTruthy();
  });
});

describe("toFactUpdate", () => {
  it("is null until id, kind, description and a value are given", () => {
    const blank = editorDraft(null);
    expect(toFactUpdate(blank)).toBeNull();
    const named = { ...blank, id: "x", kind: "x", description: "X" };
    expect(toFactUpdate(named)).toBeNull();
    expect(toFactUpdate({ ...named, dataType: "boolean" })).toBeNull();
    expect(toFactUpdate({ ...named, dataType: "list", text: "\n \n" })).toBeNull();
    expect(toFactUpdate({ ...named, text: " a " })?.value).toBe("a");
  });

  it("sends numbers as numbers, but keeps text that isn't one for the server to reject", () => {
    const d = { ...editorDraft(null), id: "x", kind: "x", description: "X", dataType: "number" as const };
    expect(toFactUpdate({ ...d, text: "2.5" })?.value).toBe(2.5);
    expect(toFactUpdate({ ...d, text: "two" })?.value).toBe("two");
  });

  it("round-trips a list fact's lines", () => {
    expect(toFactUpdate(editorDraft(LANGUAGES))?.value).toEqual(["English", "French"]);
  });
});
