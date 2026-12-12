import { useSyncExternalStore } from "react";
import {
  useQuery as useTanstackQuery,
  type DefaultError,
  type Query,
  type QueryKey,
  type UseQueryOptions,
  type UseQueryResult,
} from "@tanstack/react-query";
import {
  getApplicationStats,
  getApplications,
  getFacts,
  getProfile,
  getRuntimeSettings,
  getUsers,
  type ApplicationsParams,
} from "./api";
import type { User } from "./types";

// ── Hydration ────────────────────────────────────────────────────────────
// The server renders every query as pending: it never fetches. On the client, a subtree can
// hydrate after the queries it reads were already fetched by something hydrated earlier
// (the nav badges and the mode control sit outside each page's Suspense boundary). Its
// first client render must still match the server's HTML, so while a component hydrates it
// sees the result the server rendered, then the cached one straight after. Client-side
// navigations aren't hydration: they get the cached result at once.

const subscribeNothing = () => () => {};

/** False while this component is hydrating (and on the server); true from then on. */
export function useHydrated(): boolean {
  return useSyncExternalStore(
    subscribeNothing,
    () => true,
    () => false
  );
}

/** The server's render of a query: pending, nothing fetched yet. */
function serverResult<TData, TError>(
  result: UseQueryResult<TData, TError>,
  enabled: boolean
): UseQueryResult<TData, TError> {
  return {
    data: undefined,
    error: null,
    status: "pending",
    fetchStatus: enabled ? "fetching" : "idle",
    isPending: true,
    isLoading: enabled,
    isInitialLoading: enabled,
    isFetching: enabled,
    isSuccess: false,
    isError: false,
    isLoadingError: false,
    isRefetchError: false,
    isRefetching: false,
    isPaused: false,
    isPlaceholderData: false,
    isFetched: false,
    isFetchedAfterMount: false,
    isStale: true,
    isEnabled: enabled,
    dataUpdatedAt: 0,
    errorUpdatedAt: 0,
    errorUpdateCount: 0,
    failureCount: 0,
    failureReason: null,
    refetch: result.refetch,
    promise: result.promise,
  } as UseQueryResult<TData, TError>;
}

/**
 * `useQuery` for this app: identical, except that it renders as the server did while the
 * component hydrates (see above). Import it from here, never from TanStack directly; the
 * lint config enforces that.
 */
export function useQuery<
  TQueryFnData = unknown,
  TError = DefaultError,
  TData = TQueryFnData,
  TQueryKey extends QueryKey = QueryKey,
>(options: UseQueryOptions<TQueryFnData, TError, TData, TQueryKey>): UseQueryResult<TData, TError> {
  const result = useTanstackQuery(options);
  const hydrated = useHydrated();
  return hydrated ? result : serverResult(result, options.enabled !== false);
}

// ── Shared queries ───────────────────────────────────────────────────────
// Queries several components share. Each key is the cache entry they all read and invalidate.

export function useApplicationStats() {
  return useQuery({
    queryKey: ["application-stats"],
    queryFn: getApplicationStats,
    refetchInterval: 10_000,
  });
}

/** The review queue: awaiting_review runs, soonest deadline first. */
export const REVIEW_QUEUE_PARAMS: ApplicationsParams = {
  outcome: ["awaiting_review"],
  sort: "review_deadline_asc",
  per_page: 100,
};

export const REVIEW_QUEUE_KEY = ["applications", REVIEW_QUEUE_PARAMS] as const;

export function useReviewQueue({ enabled = true }: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: REVIEW_QUEUE_KEY,
    queryFn: () => getApplications(REVIEW_QUEUE_PARAMS),
    enabled,
    refetchInterval: 30_000,
  });
}

// ── The active user's own data ───────────────────────────────────────────
// The server answers GET /settings, /profile and /facts for whoever is active *now*. Each is
// cached under [prefix, userId] so that after a switch nothing cached for the previous user
// can render (and be edited, then saved) as the new one's: the new user's key starts empty
// and its readers show their loading state until the server answers. The prefix alone
// (["facts"]) still matches every user's entry, for invalidations.

const USER_SCOPED_PREFIXES: Record<string, true> = { "runtime-settings": true, profile: true, facts: true };

export const runtimeSettingsKey = (userId: string) => ["runtime-settings", userId] as const;
/** The active user's `facts:` list (their personal.yaml). */
export const factsKey = (userId: string) => ["facts", userId] as const;
/** The `profile:` section and cover-letter prompt, plus whether the database copy matches. */
export const profileKey = (userId: string) => ["profile", userId] as const;

/** For `cancelQueries`/`removeQueries`: the cached data of every user except `userId`. */
export function otherUsersData(userId: string) {
  return ({ queryKey: [prefix, owner] }: Query) =>
    typeof prefix === "string" && USER_SCOPED_PREFIXES[prefix] === true && owner !== userId;
}

export function useRuntimeSettings() {
  const userId = useActiveUser()?.id;
  return useQuery({
    queryKey: runtimeSettingsKey(userId ?? ""),
    queryFn: getRuntimeSettings,
    enabled: !!userId,
    refetchInterval: 30_000,
  });
}

/** Changes only when someone saves, so no polling. */
export function useFacts() {
  const userId = useActiveUser()?.id;
  return useQuery({ queryKey: factsKey(userId ?? ""), queryFn: getFacts, enabled: !!userId });
}

export function useProfile() {
  const userId = useActiveUser()?.id;
  return useQuery({ queryKey: profileKey(userId ?? ""), queryFn: getProfile, enabled: !!userId });
}

/**
 * Every user and the active one. Polled so a switch made in another tab (or by hand in
 * config/settings.yaml) reaches this one; everything else the dashboard shows is the active user's.
 */
export const USERS_KEY = ["users"] as const;

export function useUsers() {
  return useQuery({ queryKey: USERS_KEY, queryFn: getUsers, refetchInterval: 30_000 });
}

/** The active user; undefined while loading or when GET /users fails. */
export function useActiveUser(): User | undefined {
  const { data } = useUsers();
  return data?.users.find((u) => u.id === data.active_user_id);
}
