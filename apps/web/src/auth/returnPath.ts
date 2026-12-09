/**
 * Where to go after signing in. ProtectedRoute stores the page the user tried to open in
 * router state ({ from: location }); returning there keeps links such as the emailed
 * email-change confirmation (/settings?email_change_token=...) working when the browser was
 * signed out. Only in-app absolute paths are accepted; anything else falls back to "/".
 */
export function returnPathFromState(state: unknown): string {
  const from = (state as { from?: { pathname?: unknown; search?: unknown; hash?: unknown } } | null)?.from;
  const pathname = typeof from?.pathname === "string" ? from.pathname : "";
  if (!pathname.startsWith("/") || pathname.startsWith("//") || pathname.includes("\\")) return "/";
  if (pathname === "/login") return "/";
  const search = typeof from?.search === "string" && from.search.startsWith("?") ? from.search : "";
  const hash = typeof from?.hash === "string" && from.hash.startsWith("#") ? from.hash : "";
  return `${pathname}${search}${hash}`;
}
