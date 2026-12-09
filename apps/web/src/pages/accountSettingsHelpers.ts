import { ApiRequestError } from "@guilddesk/api-client";

const EMAIL_CHANGE_TOKEN_PARAM = "email_change_token";

/** The server's own message (validation details first), or a fallback for anything else. */
export function describeError(err: unknown, fallback: string): string {
  if (err instanceof ApiRequestError) {
    const detail = err.details?.find((d) => d.message)?.message;
    return detail ? `${err.message}: ${detail}` : err.message;
  }
  return fallback;
}

/**
 * Reads the confirmation token from an emailed link (?email_change_token=...) once, then
 * removes it from the address bar so it does not stay in history or leak in a Referer header.
 */
export function takeEmailChangeTokenFromUrl(): string {
  const url = new URL(window.location.href);
  const token = url.searchParams.get(EMAIL_CHANGE_TOKEN_PARAM) ?? "";
  if (token) {
    url.searchParams.delete(EMAIL_CHANGE_TOKEN_PARAM);
    window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
  }
  return token;
}
