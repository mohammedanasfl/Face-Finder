/**
 * The typed API client. Every path, parameter and response type comes from
 * schema.d.ts, which is generated from the backend (`make openapi`). If the
 * backend changes an endpoint, TypeScript shows every place that needs updating.
 *
 * Login tokens:
 *  - access token (15 min): kept only in memory, sent with every request.
 *  - refresh token (14 days): kept in localStorage so a reload keeps you logged in.
 *    When a request gets 401, we swap the refresh token for new tokens once and
 *    retry. (Trade-off: localStorage can be read by injected scripts, an httpOnly
 *    cookie can't; but cookies across the Pages and API domains bring CSRF work.)
 */
import createClient from "openapi-fetch";

import type { components, paths } from "./schema";

export type Schemas = components["schemas"];

export const API_URL: string = import.meta.env.VITE_API_URL ?? "";

const REFRESH_KEY = "facefind.refreshToken";
let accessToken: string | null = null;
const listeners = new Set<() => void>();

export const auth = {
  isLoggedIn: () => localStorage.getItem(REFRESH_KEY) !== null,
  accessToken: () => accessToken,
  setTokens(tokens: Schemas["TokenResponse"]) {
    accessToken = tokens.access_token;
    localStorage.setItem(REFRESH_KEY, tokens.refresh_token);
    listeners.forEach((notify) => notify());
  },
  clear() {
    accessToken = null;
    localStorage.removeItem(REFRESH_KEY);
    listeners.forEach((notify) => notify());
  },
  refreshToken: () => localStorage.getItem(REFRESH_KEY),
  /** For React's useSyncExternalStore: re-render when we log in or out. */
  subscribe(notify: () => void) {
    listeners.add(notify);
    return () => listeners.delete(notify);
  },
};

let refreshing: Promise<boolean> | null = null;

/** Get new tokens with the refresh token. Many requests may fail with 401 at
 * once; they all wait for the same single refresh ("single flight"). */
function refreshTokens(): Promise<boolean> {
  refreshing ??= (async () => {
    const refreshToken = auth.refreshToken();
    if (!refreshToken) return false;
    const response = await fetch(`${API_URL}/api/v1/auth/refresh`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    });
    if (!response.ok) {
      auth.clear();
      return false;
    }
    auth.setTokens(await response.json());
    return true;
  })().finally(() => {
    refreshing = null;
  });
  return refreshing;
}

/** fetch() plus login handling. Requests that bring their own Authorization
 * header (attendees' guest token) are sent untouched. */
export async function authFetch(request: Request): Promise<Response> {
  const bringsOwnToken = request.headers.has("Authorization");
  const isAuthEndpoint = new URL(request.url, location.origin).pathname.startsWith("/api/v1/auth/");
  const retry = request.clone(); // a request body can only be sent once

  if (!bringsOwnToken && accessToken) {
    request.headers.set("Authorization", `Bearer ${accessToken}`);
  }
  const response = await fetch(request);
  if (response.status !== 401 || bringsOwnToken || isAuthEndpoint) return response;

  if (await refreshTokens()) {
    retry.headers.set("Authorization", `Bearer ${accessToken}`);
    return fetch(retry);
  }
  return response;
}

export const api = createClient<paths>({ baseUrl: API_URL, fetch: authFetch });

/** An error the API answered with (RFC 7807 problem details). */
export class ApiError extends Error {
  readonly status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

type Problem = { detail?: unknown; errors?: { loc?: unknown[]; msg?: string }[] };

function describe(error: unknown, status: number): string {
  const problem = (error ?? {}) as Problem;
  const first = problem.errors?.[0];
  if (first?.msg) {
    const field = first.loc?.slice(1).join(".");
    return field ? `${field}: ${first.msg}` : first.msg;
  }
  if (typeof problem.detail === "string") return problem.detail;
  if (status === 429) return "Too many requests. Please wait a moment.";
  return "Something went wrong. Please try again.";
}

/** Await an api.GET/POST/... call: return its data, or throw an ApiError.
 * Throwing is what TanStack Query expects from a failed request. */
export async function call<T>(
  request: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<T> {
  const { data, error, response } = await request;
  if (!response.ok) throw new ApiError(response.status, describe(error, response.status));
  return data as T;
}
