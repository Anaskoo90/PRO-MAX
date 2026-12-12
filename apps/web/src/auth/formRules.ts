/**
 * Client-side mirrors of the API's own rules, so people see problems before submitting. The API
 * still decides: platform_core/security/password_policy.py and identity/domain/organization.py.
 */

export function passwordProblems(password: string): string[] {
  const problems: string[] = [];
  if (password.length < 12) problems.push("at least 12 characters");
  if (password.length > 128) problems.push("at most 128 characters");
  if (!/[A-Z]/.test(password)) problems.push("an uppercase letter");
  if (!/[a-z]/.test(password)) problems.push("a lowercase letter");
  if (!/\d/.test(password)) problems.push("a digit");
  if (!/[^\w\s]/.test(password)) problems.push("a symbol");
  return problems;
}

const SLUG = /^[a-z0-9]([a-z0-9-]{1,48}[a-z0-9])?$/;

export function isValidSlug(slug: string): boolean {
  return SLUG.test(slug);
}

/** A slug suggestion from an organization name: lower case, letters/digits/hyphens. */
export function suggestSlug(name: string): string {
  return name
    .toLowerCase()
    .normalize("NFKD")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 50)
    .replace(/-+$/g, "");
}
