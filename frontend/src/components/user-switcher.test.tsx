import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { UserSwitcher } from "@/components/user-switcher";
import { useApplicationStats } from "@/lib/queries";
import type { User, UsersResponse } from "@/lib/types";
import { router } from "@/test/navigation";
import { mockApi, renderWithClient, type ApiCall } from "@/test/render";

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
const STATS = { counts: {}, total: 0 };

/** Something else on the page reading the active user's data. */
function StatsProbe() {
  useApplicationStats();
  return null;
}

const statsFetches = (calls: ApiCall[]) => calls.filter((c) => c.path === "/applications/stats").length;
const userSelect = () => screen.getByRole("combobox", { name: "User" }) as HTMLSelectElement;

/** GET/POST /users and PUT /users/active over one list, as the server keeps them. */
function usersServer(created?: User) {
  const state: UsersResponse = { ...USERS };
  return {
    "GET /users": () => ({ body: state }),
    "POST /users": () => {
      state.users = [...state.users, created!];
      return { status: 201, body: created };
    },
    "PUT /users/active": (call: ApiCall) => {
      state.active_user_id = (call.body as { user_id: string }).user_id;
      return { body: state };
    },
  };
}

describe("UserSwitcher", () => {
  it("lists the users with the active one selected", async () => {
    mockApi({ "GET /users": { body: USERS } });
    renderWithClient(<UserSwitcher />);

    await waitFor(() => expect(userSelect().value).toBe(ADA.id));
    const options = within(userSelect()).getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual(["Ada Example", "Bob Example"]);
  });

  it("tells users with the same name apart by slug", async () => {
    const twin = { ...BOB, name: "Ada Example" };
    mockApi({ "GET /users": { body: { users: [ADA, twin], active_user_id: ADA.id } } });
    renderWithClient(<UserSwitcher />);

    await waitFor(() => expect(userSelect().value).toBe(ADA.id));
    expect(within(userSelect()).getAllByRole("option").map((o) => o.textContent)).toEqual([
      "Ada Example (default)",
      "Ada Example (bob-example)",
    ]);
  });

  it("switches on the server, refetches everything and goes to the applications list", async () => {
    const { calls } = mockApi({
      ...usersServer(),
      "GET /applications/stats": { body: STATS },
    });
    renderWithClient(
      <>
        <UserSwitcher />
        <StatsProbe />
      </>
    );
    await waitFor(() => expect(userSelect().value).toBe(ADA.id));
    await waitFor(() => expect(statsFetches(calls)).toBe(1));

    await userEvent.selectOptions(userSelect(), BOB.id);

    expect(await screen.findByText("Switched to Bob Example")).toBeTruthy();
    expect(calls.find((c) => c.method === "PUT")).toMatchObject({ path: "/users/active", body: { user_id: BOB.id } });
    expect(userSelect().value).toBe(BOB.id);
    await waitFor(() => expect(statsFetches(calls)).toBe(2));
    expect(router.push).toHaveBeenCalledWith("/applications");
    // Our own switch isn't reported as one made elsewhere.
    expect(screen.queryByText(/switched in another tab/)).toBeNull();
  });

  it("keeps the active user when the switch is refused", async () => {
    mockApi({
      "GET /users": { body: USERS },
      "PUT /users/active": { status: 404, body: { detail: { code: "user_not_found", message: "No such user." } } },
    });
    renderWithClient(<UserSwitcher />);
    await waitFor(() => expect(userSelect().value).toBe(ADA.id));

    await userEvent.selectOptions(userSelect(), BOB.id);

    expect(await screen.findByText("Couldn't switch user")).toBeTruthy();
    expect(screen.getByText("user_not_found")).toBeTruthy();
    expect(userSelect().value).toBe(ADA.id);
    expect(router.push).not.toHaveBeenCalled();
  });

  it("creates a user, then switches to it", async () => {
    const carol: User = { ...BOB, id: "u-carol", slug: "carol-o-neil", name: "Carol O'Neil", alert_emails: ["carol@example.test"] };
    const { calls } = mockApi(usersServer(carol));
    renderWithClient(<UserSwitcher />);
    await waitFor(() => expect(userSelect().value).toBe(ADA.id));

    await userEvent.click(screen.getByRole("button", { name: "New user" }));
    const form = screen.getByRole("form", { name: "New user" });
    await userEvent.type(within(form).getByLabelText("Name"), "Carol O'Neil");
    expect((within(form).getByLabelText("Slug") as HTMLInputElement).value).toBe("carol-o-neil");
    await userEvent.type(within(form).getByLabelText("Connected job emails"), "carol@example.test\n\n");
    await userEvent.click(within(form).getByRole("button", { name: "Create and switch" }));

    expect(await screen.findByText("Switched to Carol O'Neil")).toBeTruthy();
    const writes = calls.filter((c) => c.method !== "GET");
    expect(writes).toEqual([
      // An untouched slug is left to the server.
      { method: "POST", path: "/users", body: { name: "Carol O'Neil", alert_emails: ["carol@example.test"] } },
      { method: "PUT", path: "/users/active", body: { user_id: carol.id } },
    ]);
    expect(screen.queryByRole("form", { name: "New user" })).toBeNull();
    expect(userSelect().value).toBe(carol.id);
    expect(router.push).toHaveBeenCalledWith("/applications");
  });

  it("sends a slug typed by hand and shows the server's refusal inline", async () => {
    const { calls } = mockApi({
      "GET /users": { body: USERS },
      "POST /users": {
        status: 409,
        body: { detail: { code: "user_exists", message: "A user with slug bob-example already exists." } },
      },
    });
    renderWithClient(<UserSwitcher />);
    await waitFor(() => expect(userSelect().value).toBe(ADA.id));

    await userEvent.click(screen.getByRole("button", { name: "New user" }));
    const form = screen.getByRole("form", { name: "New user" });
    await userEvent.type(within(form).getByLabelText("Name"), "Robert");
    const slug = within(form).getByLabelText("Slug");
    await userEvent.clear(slug);
    await userEvent.type(slug, "bob-example");
    await userEvent.type(within(form).getByLabelText("Name"), " Example");
    // Touched: the name no longer drives it.
    expect((slug as HTMLInputElement).value).toBe("bob-example");
    await userEvent.click(within(form).getByRole("button", { name: "Create and switch" }));

    const alert = await within(form).findByRole("alert");
    expect(within(alert).getByText("Couldn't create the user")).toBeTruthy();
    expect(within(alert).getByText("user_exists")).toBeTruthy();
    expect(calls.find((c) => c.method === "POST")?.body).toEqual({
      name: "Robert Example",
      slug: "bob-example",
      alert_emails: [],
    });
    expect(calls.some((c) => c.path === "/users/active")).toBe(false);
  });

  it("refetches everything when the active user changes in another tab", async () => {
    let active = ADA.id;
    const { calls } = mockApi({
      "GET /users": () => ({ body: { ...USERS, active_user_id: active } }),
      "GET /applications/stats": { body: STATS },
    });
    const { client } = renderWithClient(
      <>
        <UserSwitcher />
        <StatsProbe />
      </>
    );
    await waitFor(() => expect(userSelect().value).toBe(ADA.id));
    await waitFor(() => expect(statsFetches(calls)).toBe(1));

    active = BOB.id;
    await client.refetchQueries({ queryKey: ["users"] });

    await waitFor(() => expect(userSelect().value).toBe(BOB.id));
    await waitFor(() => expect(statsFetches(calls)).toBe(2));
    expect(await screen.findByText("Now acting for Bob Example")).toBeTruthy();
  });

  it("says the user is unknown when the list can't load, and still offers New user", async () => {
    mockApi({
      "GET /users": {
        status: 409,
        body: { detail: { code: "no_active_user", message: "No active user; create one on the Profile page" } },
      },
    });
    renderWithClient(<UserSwitcher />);

    expect(await screen.findByRole("button", { name: /User unknown/ })).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.getByRole("button", { name: "New user" })).toBeTruthy();
  });
});
