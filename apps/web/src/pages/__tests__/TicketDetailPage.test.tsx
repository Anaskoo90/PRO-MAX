import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { ApiRequestError } from "@guilddesk/api-client";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({
    status: "authenticated",
    user: { id: "u1", org_id: "org-1", email: "a@b.com", display_name: "A", status: "active", mfa_enabled: false },
  }),
}));

vi.mock("../../api/apiClient", () => ({
  api: {
    ticketDetail: {
      get: vi.fn(),
      listAllMessages: vi.fn(),
      listAttachments: vi.fn(),
      downloadAttachment: vi.fn(),
      discordNames: vi.fn(),
      resolve: vi.fn(),
      reopen: vi.fn(),
      reply: vi.fn(),
      retryDelivery: vi.fn(),
      setPriority: vi.fn(),
      timeline: vi.fn().mockResolvedValue([]),
      escalate: vi.fn(),
      clearEscalation: vi.fn(),
    },
    discord: { listMemberLinks: vi.fn().mockResolvedValue([]) },
    // The ticket's Orders section (orders/TicketOrders.tsx).
    organizations: { searchMembers: vi.fn().mockResolvedValue({ data: [], total: 0, page: 1, page_size: 100, total_pages: 1 }) },
    work: {
      listOrders: vi.fn().mockResolvedValue({ data: [], total: 0, page: 1, page_size: 20, total_pages: 1 }),
      createOrder: vi.fn(),
      listLinkedTasks: vi.fn().mockResolvedValue([
        { link_id: "l1", task_id: "task-9", project_id: "p1", title: "Design the logo", status: "in_progress", priority: "medium" },
      ]),
    },
  },
}));

import { api } from "../../api/apiClient";
import { TicketDetailPage } from "../TicketDetailPage";

const TICKET = {
  id: "t1", org_id: "org-1", ticket_number: 7, title: "Can't log in", status: "claimed", discord_guild_id: "g",
  discord_channel_id: "c1", category_id: null, opener_discord_user_id: "111", opener_user_id: null,
  claimed_by_discord_user_id: "222", claimed_by_user_id: null, created_at: "2026-12-12T10:00:00Z",
  closed_at: null, closed_by_discord_user_id: null, closed_by_user_id: null,
};
const MESSAGES = [
  { id: "m1", ticket_id: "t1", body: "first", author_discord_user_id: "111", author_user_id: null,
    discord_message_id: "1", is_internal: false, created_at: "2026-12-12T10:00:01Z" },
  { id: "m2", ticket_id: "t1", body: "second <script>alert(1)</script>", author_discord_user_id: "222",
    author_user_id: null, discord_message_id: "2", is_internal: false, created_at: "2026-12-12T10:00:02Z" },
];
const PNG = { id: "a1", ticket_id: "t1", filename: "shot.png", content_type: "image/png", size_bytes: 2048,
  uploaded_by_discord_user_id: "111", uploaded_by_user_id: null, created_at: "2026-12-12T10:00:03Z" };
const SVG = { ...PNG, id: "a2", filename: "logo.svg", content_type: "image/svg+xml" };

beforeEach(() => {
  vi.mocked(api.ticketDetail.discordNames).mockReset().mockResolvedValue({});
  vi.mocked(api.discord.listMemberLinks).mockReset().mockResolvedValue([]);
  vi.mocked(api.organizations.searchMembers).mockReset().mockResolvedValue(
    { data: [], total: 0, page: 1, page_size: 100, total_pages: 1 } as never);
  vi.mocked(api.ticketDetail.get).mockReset().mockResolvedValue(TICKET);
  vi.mocked(api.ticketDetail.listAllMessages).mockReset().mockResolvedValue(MESSAGES);
  vi.mocked(api.ticketDetail.listAttachments).mockReset().mockResolvedValue([PNG, SVG]);
  vi.mocked(api.ticketDetail.downloadAttachment).mockReset().mockResolvedValue(new Blob(["x"]));
  globalThis.URL.createObjectURL = vi.fn(() => "blob:preview");
  globalThis.URL.revokeObjectURL = vi.fn();
});

function renderPage(path = "/tickets/t1") {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/tickets/:ticketId" element={<TicketDetailPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("TicketDetailPage", () => {
  it("shows the ticket's activity with who did what", async () => {
    vi.mocked(api.ticketDetail.discordNames).mockResolvedValue({ "222": "Bob" });
    vi.mocked(api.ticketDetail.timeline).mockResolvedValue([
      { occurred_at: "2026-12-19T10:00:00Z", action: "ticket_claimed", actor_user_id: null,
        details: { claimed_by_discord_user_id: "222" } },
      { occurred_at: "2026-12-19T10:05:00Z", action: "ticket_priority_changed", actor_user_id: "u1",
        details: { from: "normal", to: "urgent" } },
      { occurred_at: "2026-12-19T10:06:00Z", action: "order_updated", actor_user_id: "u1",
        details: { order_number: 3, changed: ["payment_status"], payment_status: "received" } },
    ]);
    renderPage();
    const activity = await screen.findByRole("list", { name: "Activity" });
    const items = within(activity).getAllByRole("listitem").map((li) => li.textContent ?? "");
    expect(items[0]).toMatch(/Claimed by Bob · in Discord$/);
    expect(items[1]).toMatch(/Priority: Normal → Urgent · /);
    expect(items[2]).toMatch(/Order #3 paid · /);
  });


  it("reopens a closed ticket and shows the notice on its way to Discord", async () => {
    vi.mocked(api.ticketDetail.get).mockResolvedValue({ ...TICKET, status: "closed" });
    vi.mocked(api.ticketDetail.reopen).mockResolvedValue({ ...TICKET, status: "claimed" });
    renderPage();
    const reopen = await screen.findByRole("button", { name: "Reopen" });
    vi.mocked(api.ticketDetail.listAllMessages).mockResolvedValue([...MESSAGES, {
      id: "m9", ticket_id: "t1", body: "↩️ This ticket was reopened. You can reply here again.",
      author_discord_user_id: null, author_user_id: "u1", discord_message_id: null, is_internal: false,
      created_at: "2026-12-19T01:00:00Z", delivery_status: "pending" }]);
    await userEvent.click(reopen);
    expect(api.ticketDetail.reopen).toHaveBeenCalledWith("org-1", "t1");
    expect(await screen.findByText(/This ticket was reopened/)).toBeInTheDocument();
    expect(screen.getByText("Sending to Discord…")).toBeInTheDocument();
    expect(screen.getByRole("form", { name: "Reply to the customer" })).toBeInTheDocument();
  });


  it("changes the priority", async () => {
    vi.mocked(api.ticketDetail.setPriority).mockResolvedValue({ ...TICKET, priority: "urgent" });
    renderPage();
    await userEvent.selectOptions(await screen.findByRole("combobox", { name: "Priority" }), "urgent");
    expect(api.ticketDetail.setPriority).toHaveBeenCalledWith("org-1", "t1", "urgent");
    expect(screen.getByRole("combobox", { name: "Priority" })).toHaveValue("urgent");
  });

  it("escalates to a teammate with a reason, then shows who has it and lets them mark it handled", async () => {
    vi.mocked(api.organizations.searchMembers).mockResolvedValue({
      data: [{ id: "u1", display_name: "A", email: "a@b.com" }, { id: "m-lead", display_name: "Lead", email: "l@b.com" }],
      total: 2, page: 1, page_size: 100, total_pages: 1,
    } as never);
    const escalated = { ...TICKET, escalated_to_user_id: "m-lead", escalated_by_user_id: "u1",
      escalation_reason: "Refund over limit", escalated_at: "2026-12-19T01:00:00Z" };
    vi.mocked(api.ticketDetail.escalate).mockResolvedValue(escalated);
    vi.mocked(api.ticketDetail.clearEscalation).mockResolvedValue({ ...TICKET, escalated_to_user_id: null });
    renderPage();
    const form = await screen.findByRole("form", { name: "Escalate this ticket" });
    const to = within(form).getByRole("combobox");
    await vi.waitFor(() => expect(within(to).queryByRole("option", { name: "Lead" })).toBeInTheDocument());
    expect(within(to).queryByRole("option", { name: "A" })).not.toBeInTheDocument(); // not yourself
    await userEvent.selectOptions(to, "m-lead");
    await userEvent.type(within(form).getByRole("textbox"), "Refund over limit");
    await userEvent.click(within(form).getByRole("button", { name: "Escalate" }));
    expect(api.ticketDetail.escalate).toHaveBeenCalledWith("org-1", "t1", "m-lead", "Refund over limit");
    const panel = await screen.findByRole("region", { name: "Escalation" });
    expect(within(panel).getByText("Lead")).toBeInTheDocument();
    expect(within(panel).getByText("Refund over limit")).toBeInTheDocument();
    await userEvent.click(within(panel).getByRole("button", { name: "Mark handled" }));
    expect(api.ticketDetail.clearEscalation).toHaveBeenCalledWith("org-1", "t1");
    expect(await screen.findByRole("form", { name: "Escalate this ticket" })).toBeInTheDocument();
  });


  it("replies to the customer through the bot and shows how far the reply got", async () => {
    const reply = { id: "m9", ticket_id: "t1", body: "On its way", author_discord_user_id: null, author_user_id: "u1",
      discord_message_id: null, is_internal: false, created_at: "2026-12-12T10:05:00Z", delivery_status: "pending" as const };
    vi.mocked(api.ticketDetail.reply).mockResolvedValue(reply);
    renderPage();
    const box = await screen.findByRole("form", { name: "Reply to the customer" });
    await userEvent.type(within(box).getByRole("textbox"), "  On its way ");
    await userEvent.click(within(box).getByRole("button", { name: "Send reply" }));
    expect(api.ticketDetail.reply).toHaveBeenCalledWith("org-1", "t1", "On its way");
    const conversation = screen.getByRole("list", { name: "Conversation" });
    expect(within(conversation).getByText("On its way")).toBeInTheDocument();
    expect(within(conversation).getByText("Sending to Discord…")).toBeInTheDocument();
    expect(within(box).getByRole("textbox")).toHaveValue("");
  });

  it("offers to send a reply that didn't reach Discord again", async () => {
    const failed = { id: "m9", ticket_id: "t1", body: "Lost", author_discord_user_id: null, author_user_id: "u1",
      discord_message_id: null, is_internal: false, created_at: "2026-12-12T10:05:00Z", delivery_status: "failed" as const };
    vi.mocked(api.ticketDetail.listAllMessages).mockResolvedValue([...MESSAGES, failed]);
    vi.mocked(api.ticketDetail.retryDelivery).mockResolvedValue({ ...failed, delivery_status: "sent" });
    renderPage();
    expect(await screen.findByText("Not delivered to Discord")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Send again" }));
    expect(api.ticketDetail.retryDelivery).toHaveBeenCalledWith("org-1", "t1", "m9");
    expect(await screen.findByText("Sent to Discord")).toBeInTheDocument();
  });

  it("has no reply box on a closed ticket", async () => {
    vi.mocked(api.ticketDetail.get).mockResolvedValue({ ...TICKET, status: "closed" });
    renderPage();
    await screen.findByRole("list", { name: "Conversation" });
    expect(screen.queryByRole("form", { name: "Reply to the customer" })).not.toBeInTheDocument();
  });


  it("names a linked Discord account by its GuildDesk member and hands them the ticket's orders", async () => {
    const claimer = TICKET.claimed_by_discord_user_id ?? "555";
    vi.mocked(api.ticketDetail.get).mockResolvedValue({ ...TICKET, status: "claimed", claimed_by_discord_user_id: claimer });
    vi.mocked(api.discord.listMemberLinks).mockResolvedValue([
      { user_id: "m-sara", discord_user_id: claimer, linked_at: "2026-12-18T10:00:00Z" },
    ]);
    vi.mocked(api.organizations.searchMembers).mockResolvedValue({
      data: [{ id: "m-sara", display_name: "Sara (staff)", email: "sara@example.com" }],
      total: 1, page: 1, page_size: 100, total_pages: 1,
    } as never);
    renderPage();
    expect((await screen.findAllByText("Sara (staff)")).length).toBeGreaterThan(0);
    const form = await screen.findByRole("form", { name: "Create order for this ticket" });
    const selects = [...form.querySelectorAll("select")];
    const handledBy = selects[selects.length - 1];
    await vi.waitFor(() => expect(handledBy.value).toBe("m-sara"));
  });


  it("lets staff mark a ticket resolved and reopen it", async () => {
    const resolvedAt = "2026-12-13T09:00:00Z";
    vi.mocked(api.ticketDetail.resolve).mockReset().mockResolvedValue({
      ...TICKET, status: "resolved", resolved_at: resolvedAt, resolved_by_discord_user_id: null,
      resolved_by_user_id: "u1",
    });
    vi.mocked(api.ticketDetail.reopen).mockReset().mockResolvedValue(TICKET);
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Mark resolved" }));
    expect(api.ticketDetail.resolve).toHaveBeenCalledWith("org-1", "t1");
    expect(await screen.findByText("Resolved", { selector: "dt" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reopen" }));
    expect(api.ticketDetail.reopen).toHaveBeenCalledWith("org-1", "t1");
    expect(await screen.findByRole("button", { name: "Mark resolved" })).toBeInTheDocument();
  });

  it("shows why a resolve failed", async () => {
    vi.mocked(api.ticketDetail.resolve).mockReset().mockRejectedValue(new Error("boom"));
    renderPage();
    await userEvent.click(await screen.findByRole("button", { name: "Mark resolved" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not update this ticket.");
  });


  it("shows Discord names the bot reported instead of raw IDs", async () => {
    vi.mocked(api.ticketDetail.discordNames).mockResolvedValue({ "222": "Mo Mate" });
    renderPage();
    expect(await screen.findByText("Mo Mate", { selector: "dd" })).toBeInTheDocument();
    expect(screen.queryByText("Discord user 222", { selector: "dd" })).toBeNull();
    expect(api.ticketDetail.discordNames).toHaveBeenCalledWith("org-1", expect.arrayContaining(["222"]));
  });

  it("still shows the IDs when the names can't be loaded", async () => {
    vi.mocked(api.ticketDetail.discordNames).mockRejectedValue(new Error("down"));
    renderPage();
    expect(await screen.findByText("Discord user 222", { selector: "dd" })).toBeInTheDocument();
  });

  it("shows the ticket, the whole conversation in order, and its attachments", async () => {
    renderPage();

    expect(await screen.findByRole("heading", { name: "#7 Can't log in" })).toBeInTheDocument();
    const conversation = screen.getByRole("list", { name: "Conversation" });
    const items = within(conversation).getAllByRole("listitem");
    expect(items.map((li) => li.querySelector("p")?.textContent)).toEqual(["first", "second <script>alert(1)</script>"]);
    expect(document.querySelector("script")).toBeNull(); // message text is rendered as text, never HTML
    expect(screen.getByText("Discord user 222", { selector: "dd" })).toBeInTheDocument();
    expect(within(screen.getByRole("list", { name: "Attachments" })).getAllByRole("listitem")).toHaveLength(2);
  });

  it("previews raster images but never SVG", async () => {
    renderPage();
    await screen.findByRole("img", { name: "shot.png" });

    expect(screen.queryByRole("img", { name: "logo.svg" })).toBeNull();
    expect(api.ticketDetail.downloadAttachment).toHaveBeenCalledWith("org-1", "t1", "a1");
    expect(api.ticketDetail.downloadAttachment).not.toHaveBeenCalledWith("org-1", "t1", "a2");
  });

  it("downloads an attachment with the signed-in user's own request", async () => {
    renderPage();
    await screen.findByText("logo.svg");
    const row = screen.getByText("logo.svg").closest("li") as HTMLElement;

    await userEvent.setup().click(within(row).getByRole("button", { name: "Download" }));

    expect(api.ticketDetail.downloadAttachment).toHaveBeenCalledWith("org-1", "t1", "a2");
  });

  it("says a ticket from elsewhere or a bad link is not found", async () => {
    vi.mocked(api.ticketDetail.get).mockRejectedValue(
      new ApiRequestError(404, { code: "NOT_FOUND", message: "Resource not found", correlation_id: null, details: [] }),
    );

    renderPage("/tickets/not-a-uuid");

    expect(await screen.findByRole("heading", { name: "Ticket not found" })).toBeInTheDocument();
  });

  it("offers a retry when loading fails for another reason", async () => {
    vi.mocked(api.ticketDetail.get).mockRejectedValueOnce(new Error("boom"));

    renderPage();
    await userEvent.setup().click(await screen.findByRole("button", { name: "Try again" }));

    expect(await screen.findByRole("heading", { name: "#7 Can't log in" })).toBeInTheDocument();
  });

  it("shows the ticket's orders section with a form to create one", async () => {
    renderPage();
    expect(await screen.findByRole("region", { name: "Orders for this ticket" })).toBeInTheDocument();
    expect(await screen.findByText("No orders from this ticket yet.")).toBeInTheDocument();
    expect(api.work.listOrders).toHaveBeenCalledWith("org-1", { ticket_id: TICKET.id });
  });

  it("lists the tasks linked to the ticket with links to them", async () => {
    renderPage();
    const section = await screen.findByRole("region", { name: "Linked tasks" });
    const link = await within(section).findByRole("link", { name: "Design the logo" });
    expect(link).toHaveAttribute("href", "/tasks/task-9");
    expect(api.work.listLinkedTasks).toHaveBeenCalledWith("ticket", TICKET.id);
  });
});
