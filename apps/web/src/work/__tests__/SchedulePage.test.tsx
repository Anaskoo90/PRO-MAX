import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({
    status: "authenticated",
    user: { id: "u1", org_id: "org-1", email: "a@b.com", display_name: "Boss", status: "active", mfa_enabled: false },
  }),
}));

vi.mock("../../api/apiClient", () => ({
  api: {
    roles: { listForMember: vi.fn().mockResolvedValue([{ name: "org_owner" }]) },
    organizations: {
      searchMembers: vi.fn().mockResolvedValue({
        data: [{ id: "m1", display_name: "Mo", email: "mo@example.com" }], page: 1, page_size: 100, total: 1, total_pages: 1,
      }),
    },
    work: {
      listShifts: vi.fn(),
      onNow: vi.fn().mockResolvedValue([]),
      listLeave: vi.fn().mockResolvedValue([]),
      addShift: vi.fn().mockResolvedValue({}),
      deleteShift: vi.fn(),
      getAutoAssign: vi.fn().mockResolvedValue({ enabled: false }),
      setAutoAssign: vi.fn().mockResolvedValue({ enabled: true }),
      runAutoAssign: vi.fn().mockResolvedValue([]),
    },
  },
}));

import { api } from "../../api/apiClient";
import { SchedulePage } from "../SchedulePage";

const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";

beforeEach(() => {
  vi.mocked(api.work.listShifts).mockReset().mockResolvedValue([
    { id: "s1", user_id: "m1", weekday: 0, start_time: "09:00", end_time: "17:00", timezone: TZ },
    { id: "s2", user_id: "m1", weekday: 1, start_time: "10:00", end_time: "12:00", timezone: "Pacific/Auckland" },
  ]);
  vi.mocked(api.work.addShift).mockClear();
});

describe("SchedulePage", () => {
  it("sends this browser's time zone with a new shift", async () => {
    render(<SchedulePage />);
    await userEvent.selectOptions(await screen.findByLabelText("Shift member"), "m1");
    await userEvent.click(screen.getByRole("button", { name: "Add shift" }));
    expect(api.work.addShift).toHaveBeenCalledWith(
      "org-1", expect.objectContaining({ user_id: "m1", weekday: 0, timezone: TZ }),
    );
  });

  it("names the time zone only for shifts set on another clock", async () => {
    render(<SchedulePage />);
    expect(await screen.findByText(/10:00–12:00 \(Pacific\/Auckland\)/)).toBeInTheDocument();
    expect(screen.getByText("09:00–17:00")).toBeInTheDocument();
  });

  it("lets a manager turn on handing over and sharing out, and run it now", async () => {
    render(<SchedulePage />);
    const toggle = await screen.findByLabelText("Hand over and share out tickets by shift");
    expect(toggle).not.toBeChecked();
    vi.mocked(api.work.getAutoAssign).mockResolvedValue({ enabled: true });
    vi.mocked(api.work.runAutoAssign).mockResolvedValue([
      { ticket_id: "t1", ticket_number: 7, kind: "handed_over", from_user_id: "m2", to_user_id: "m1" },
    ]);
    await userEvent.click(toggle);
    expect(api.work.setAutoAssign).toHaveBeenCalledWith("org-1", true);
    await userEvent.click(await screen.findByRole("button", { name: "Do it now" }));
    expect(api.work.runAutoAssign).toHaveBeenCalledWith("org-1");
    expect(await screen.findByRole("status")).toHaveTextContent(/#7 →/);
  });
});
