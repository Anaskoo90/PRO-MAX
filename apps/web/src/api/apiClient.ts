import { createApiClient } from "@guilddesk/api-client";

/**
 * Development: always the app's own origin ("" = same origin), proxied to the API by the Vite
 * dev server (vite.config.ts), so the browser never sends a cross-origin request. Production
 * builds: VITE_API_BASE_URL, or the same origin when the app and the API share one.
 */
export function resolveApiBaseUrl(env: { DEV?: boolean; VITE_API_BASE_URL?: string }): string {
  if (env.DEV) {
    return "";
  }
  return env.VITE_API_BASE_URL ?? "";
}

const API_BASE_URL = resolveApiBaseUrl(import.meta.env);

// The access token lives only in this module's memory: never in localStorage/sessionStorage, so a
// script running in the page cannot carry it away, and it is gone when the tab closes. The
// long-lived refresh token is not visible to JavaScript at all (HttpOnly cookie, cookie mode).
const tokenHolder: { accessToken: string | null } = { accessToken: null };

export function setAccessToken(token: string | null): void {
  tokenHolder.accessToken = token;
}

export const api = createApiClient({
  baseUrl: API_BASE_URL,
  getAccessToken: () => tokenHolder.accessToken,
  authMode: "cookie",
});

/** Installed by AuthProvider: refreshes the access token when a request gets a 401. */
export function setUnauthorizedHandler(handler: (() => Promise<boolean>) | undefined): void {
  api.client.setUnauthorizedHandler(handler);
}
