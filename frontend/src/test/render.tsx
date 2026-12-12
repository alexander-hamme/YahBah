import { QueryClientProvider } from "@tanstack/react-query";
import { render } from "@testing-library/react";
import { vi } from "vitest";
import { makeQueryClient } from "@/components/providers";
import { Toaster } from "@/components/toaster";

/** Render inside the app's real QueryClient setup (MutationCache error toasts), without retries. */
export function renderWithClient(ui: React.ReactElement) {
  const client = makeQueryClient();
  client.setDefaultOptions({ queries: { retry: false, staleTime: 0 }, mutations: { retry: false } });
  const result = render(
    <QueryClientProvider client={client}>
      {ui}
      <Toaster />
    </QueryClientProvider>
  );
  return { ...result, client };
}

export interface ApiCall {
  method: string;
  path: string;
  body: unknown;
}

export type Reply = { status?: number; body: unknown };
/** A reply, or a function of the call returning one (a promise delays the response until it settles). */
type Handler = Reply | ((call: ApiCall) => Reply | Promise<Reply>);

/** The one user `mockApi` reports unless a test mocks GET /users: every page acts for an active user. */
export const TEST_USER = {
  id: "u-test",
  slug: "default",
  name: "Test User",
  alert_emails: [],
  created_at: "2026-01-01T00:00:00Z",
} as const;

/**
 * Stub fetch for `/api/...` calls. Keys are "METHOD /path" (query string ignored unless the key
 * has one). Unmatched calls fail the test with a 599 so they're easy to spot. GET /users
 * answers with `TEST_USER` active unless the test mocks it.
 */
export function mockApi(handlers: Record<string, Handler>) {
  const withUser: Record<string, Handler> = {
    "GET /users": { body: { users: [TEST_USER], active_user_id: TEST_USER.id } },
    ...handlers,
  };
  const calls: ApiCall[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new URL(String(input), "http://localhost");
    const method = (init?.method ?? "GET").toUpperCase();
    const path = url.pathname.replace(/^\/api/, "");
    const body = typeof init?.body === "string" ? JSON.parse(init.body) : undefined;
    const call = { method, path: path + url.search, body };
    calls.push(call);
    const handler = withUser[`${method} ${path}${url.search}`] ?? withUser[`${method} ${path}`];
    const reply: Reply = handler
      ? typeof handler === "function"
        ? await handler(call)
        : handler
      : { status: 599, body: { detail: { code: "unmocked", message: `${method} ${path}` } } };
    return new Response(JSON.stringify(reply.body), {
      status: reply.status ?? 200,
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", fetchMock);
  return { calls, fetchMock };
}

export const SETTINGS_REVIEW = {
  submission_mode: "review",
  review_window_hours: 48,
  browser_headed_fallback: true,
} as const;
