import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({ api: { auth: { registerOrganization: vi.fn() } } }));

import { api } from "../../api/apiClient";
import { SignUpPage } from "../SignUpPage";
import { isValidSlug, passwordProblems, suggestSlug } from "../formRules";

// Generated per run so no fixed credential-looking literal lives in the repository.
const STRONG = ["Aa1!", crypto.randomUUID()].join("");

beforeEach(() => {
  vi.mocked(api.auth.registerOrganization).mockReset();
});

const renderPage = () => render(<MemoryRouter><SignUpPage /></MemoryRouter>);

async function fill(user: ReturnType<typeof userEvent.setup>, password = STRONG) {
  await user.type(screen.getByLabelText("Organization name"), "Acme Guild");
  await user.type(screen.getByLabelText("Your name"), "Ada");
  await user.type(screen.getByLabelText("Email"), "ada@example.com");
  await user.type(screen.getByLabelText("Password"), password);
  await user.type(screen.getByLabelText("Confirm password"), password);
}

describe("SignUpPage", () => {
  it("suggests a sign-in name, creates the organization and asks to verify the email", async () => {
    const user = userEvent.setup();
    vi.mocked(api.auth.registerOrganization).mockResolvedValue({ id: "o", name: "Acme Guild", slug: "acme-guild", status: "active" });
    renderPage();

    await fill(user);
    expect(screen.getByLabelText("Sign-in name")).toHaveValue("acme-guild");
    await user.click(screen.getByRole("button", { name: "Create organization" }));

    expect(api.auth.registerOrganization).toHaveBeenCalledWith({
      orgName: "Acme Guild", slug: "acme-guild", ownerEmail: "ada@example.com", ownerPassword: STRONG,
      ownerDisplayName: "Ada",
    });
    expect(await screen.findByRole("heading", { name: "Check your email" })).toBeInTheDocument();
  });

  it("refuses a weak password before calling the API", async () => {
    const user = userEvent.setup();
    renderPage();

    await fill(user, "short");
    await user.click(screen.getByRole("button", { name: "Create organization" }));

    expect(screen.getByText(/Your password needs/)).toBeInTheDocument();
    expect(api.auth.registerOrganization).not.toHaveBeenCalled();
  });

  it("shows the API's reason, e.g. a taken sign-in name", async () => {
    const user = userEvent.setup();
    vi.mocked(api.auth.registerOrganization).mockImplementation(() =>
      Promise.reject(new ApiRequestError(409, { code: "CONFLICT", message: "Slug already taken", correlation_id: null, details: [] })),
    );
    renderPage();

    await fill(user);
    await user.click(screen.getByRole("button", { name: "Create organization" }));

    expect(await screen.findByText("Slug already taken")).toBeInTheDocument();
  });

  it("explains the rate limit", async () => {
    const user = userEvent.setup();
    vi.mocked(api.auth.registerOrganization).mockImplementation(() =>
      Promise.reject(new ApiRequestError(429, { code: "RATE_LIMITED", message: "Rate limit exceeded", correlation_id: null, details: [] })),
    );
    renderPage();

    await fill(user);
    await user.click(screen.getByRole("button", { name: "Create organization" }));

    expect(await screen.findByText(/Too many sign-up attempts/)).toBeInTheDocument();
  });
});

describe("form rules mirror the API", () => {
  it("checks passwords like PasswordPolicy", () => {
    expect(passwordProblems(STRONG)).toEqual([]);
    expect(passwordProblems("alllowercase1!")).toContain("an uppercase letter");
    expect(passwordProblems("Sh0rt!")).toContain("at least 12 characters");
  });

  it("checks and suggests slugs like the organization rules", () => {
    expect(isValidSlug("acme-guild")).toBe(true);
    expect(isValidSlug("-acme")).toBe(false);
    expect(isValidSlug("Acme")).toBe(false);
    expect(suggestSlug("  Café Crew!! ")).toBe("cafe-crew");
  });
});
