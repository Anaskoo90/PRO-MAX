import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { PrivacyPage } from "../PrivacyPage";

describe("PrivacyPage", () => {
  it("says what is kept, what is not, for how long, and how to ask for removal", () => {
    render(<MemoryRouter><PrivacyPage /></MemoryRouter>);
    for (const heading of ["Privacy", "What is kept", "What is not kept", "Who can see it", "How long", "Your choices"]) {
      expect(screen.getByRole("heading", { name: heading })).toBeInTheDocument();
    }
    expect(screen.getByText(/GuildDesk never charges or moves money/)).toBeInTheDocument();
    expect(screen.getByText(/the bot keeps only what is written in tickets/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to sign in" })).toHaveAttribute("href", "/login");
  });
});
