/**
 * Reads a one-time token from an emailed link (?token=...) once, then removes it from the
 * address bar so it does not stay in history or leak in a Referer header.
 */
export function takeTokenFromUrl(param = "token"): string {
  const url = new URL(window.location.href);
  const token = url.searchParams.get(param) ?? "";
  if (token) {
    url.searchParams.delete(param);
    window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
  }
  return token;
}

/** Organization and email the sign-in page passes along, so people need not retype them. */
export function prefillFromState(state: unknown): { orgSlug: string; email: string } {
  const s = (state ?? {}) as { orgSlug?: unknown; email?: unknown };
  return {
    orgSlug: typeof s.orgSlug === "string" ? s.orgSlug : "",
    email: typeof s.email === "string" ? s.email : "",
  };
}
