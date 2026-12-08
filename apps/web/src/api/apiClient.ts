import { createApiClient } from "@guilddesk/api-client";

const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "http://localhost:8000";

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
