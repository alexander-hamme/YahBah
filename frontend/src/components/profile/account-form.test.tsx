import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { AccountForm } from "@/components/profile/account-form";
import type { User, UsersResponse } from "@/lib/types";
import { mockApi, renderWithClient } from "@/test/render";

const ADA: User = {
  id: "u-ada",
  slug: "default",
  name: "Ada Example",
  alert_emails: ["ada@example.test"],
  created_at: "2026-01-01T00:00:00Z",
};
const BOB: User = {
  id: "u-bob",
  slug: "bob-example",
  name: "Bob Example",
  alert_emails: [],
  created_at: "2026-02-01T00:00:00Z",
};
const USERS: UsersResponse = { users: [ADA, BOB], active_user_id: ADA.id };

const account = () => screen.getByRole("form", { name: "Account" });
const saveButton = () => screen.getByRole("button", { name: "Save account" }) as HTMLButtonElement;

describe("AccountForm", () => {
  it("shows the active user's account, with Save off until something changes", async () => {
    mockApi({ "GET /users": { body: USERS } });
    renderWithClient(<AccountForm />);

    expect(await screen.findByRole("heading", { name: "Account: Ada Example (default)" })).toBeTruthy();
    expect((within(account()).getByLabelText("Name") as HTMLInputElement).value).toBe("Ada Example");
    expect((within(account()).getByLabelText("Connected job emails") as HTMLTextAreaElement).value).toBe(
      "ada@example.test"
    );
    expect(saveButton().disabled).toBe(true);
  });

  it("saves the connected emails, one per line", async () => {
    const saved: User = { ...ADA, alert_emails: ["ada@example.test", "ada.jobs@example.test"] };
    const { calls } = mockApi({ "GET /users": { body: USERS }, "PUT /users/u-ada": { body: saved } });
    renderWithClient(<AccountForm />);
    await screen.findByRole("heading", { name: "Account: Ada Example (default)" });

    await userEvent.type(within(account()).getByLabelText("Connected job emails"), "\nada.jobs@example.test\n");
    expect(saveButton().disabled).toBe(false);
    await userEvent.click(saveButton());

    expect(await screen.findByText("Account saved")).toBeTruthy();
    expect(calls.find((c) => c.method === "PUT")?.body).toEqual({
      name: "Ada Example",
      alert_emails: ["ada@example.test", "ada.jobs@example.test"],
    });
    await waitFor(() => expect(saveButton().disabled).toBe(true));
    expect((within(account()).getByLabelText("Connected job emails") as HTMLTextAreaElement).value).toBe(
      "ada@example.test\nada.jobs@example.test"
    );
  });

  it("shows the server's rejection of a bad email inline", async () => {
    mockApi({
      "GET /users": { body: USERS },
      "PUT /users/u-ada": {
        status: 422,
        body: { detail: { code: "invalid_user", message: "not-an-email is not an email address." } },
      },
    });
    renderWithClient(<AccountForm />);
    await screen.findByRole("heading", { name: "Account: Ada Example (default)" });

    await userEvent.type(within(account()).getByLabelText("Connected job emails"), "\nnot-an-email");
    await userEvent.click(saveButton());

    const alert = await within(account()).findByRole("alert");
    expect(within(alert).getByText("Couldn't save the account")).toBeTruthy();
    expect(within(alert).getByText("not-an-email is not an email address.")).toBeTruthy();
    expect(within(alert).getByText("invalid_user")).toBeTruthy();
    expect(screen.queryByText("Account saved")).toBeNull();
  });

  it("asks before deleting another user, and shows a refusal inline", async () => {
    const { calls } = mockApi({
      "GET /users": { body: USERS },
      "DELETE /users/u-bob": {
        status: 409,
        body: { detail: { code: "user_has_data", message: "Bob Example has runs or scheduled jobs." } },
      },
    });
    renderWithClient(<AccountForm />);
    await screen.findByRole("heading", { name: "Account: Ada Example (default)" });

    // The active user is never offered for deletion.
    expect(screen.queryByRole("button", { name: "Delete user Ada Example" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Delete user Bob Example" }));
    const confirm = screen.getByRole("group", { name: "Confirm deleting Bob Example" });
    expect(within(confirm).getByText(/Files in config\/users\/bob-example\/ stay on disk/)).toBeTruthy();
    expect(calls.some((c) => c.method === "DELETE")).toBe(false);
    await userEvent.click(within(confirm).getByRole("button", { name: "Yes, delete" }));

    const alert = await screen.findByRole("alert");
    expect(within(alert).getByText("Couldn't delete Bob Example")).toBeTruthy();
    expect(within(alert).getByText("Bob Example has runs or scheduled jobs.")).toBeTruthy();
    expect(within(alert).getByText("user_has_data")).toBeTruthy();
    // The confirmation closes; the user stays, with the reason under it.
    expect(screen.queryByRole("group", { name: "Confirm deleting Bob Example" })).toBeNull();
    expect(screen.getByRole("button", { name: "Delete user Bob Example" })).toBeTruthy();
  });

  it("deletes another user", async () => {
    let users = USERS;
    const { calls } = mockApi({
      "GET /users": () => ({ body: users }),
      "DELETE /users/u-bob": () => {
        users = { ...USERS, users: [ADA] };
        return { status: 204, body: undefined };
      },
    });
    renderWithClient(<AccountForm />);
    await screen.findByRole("heading", { name: "Account: Ada Example (default)" });

    await userEvent.click(screen.getByRole("button", { name: "Delete user Bob Example" }));
    await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));

    expect(await screen.findByText("Deleted Bob Example")).toBeTruthy();
    expect(calls.filter((c) => c.method === "DELETE").map((c) => c.path)).toEqual(["/users/u-bob"]);
    await waitFor(() => expect(screen.queryByRole("button", { name: /Delete user/ })).toBeNull());
    expect(screen.getByText(/None\. Add one with the New user button/)).toBeTruthy();
  });

  it("offers no deletion when there's only one user", async () => {
    mockApi({ "GET /users": { body: { users: [ADA], active_user_id: ADA.id } } });
    renderWithClient(<AccountForm />);
    await screen.findByRole("heading", { name: "Account: Ada Example (default)" });

    expect(screen.queryByRole("button", { name: /Delete user/ })).toBeNull();
    expect(screen.getByText(/None\. Add one with the New user button/)).toBeTruthy();
  });
});
