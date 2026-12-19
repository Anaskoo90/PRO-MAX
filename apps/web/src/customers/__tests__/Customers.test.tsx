import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@guilddesk/api-client";

vi.mock("../../auth/AuthContext", () => ({
  useAuth: () => ({ user: { id: "u1", org_id: "org-1", email: "a@b.com", display_name: "A", status: "active" } }),
}));
vi.mock("../../api/apiClient", () => ({
  api: {
    work: { listCustomers: vi.fn(), getCustomer: vi.fn(), listOrders: vi.fn() },
    tickets: { search: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { CustomerPage } from "../CustomerPage";
import { CustomersPage } from "../CustomersPage";

const amira = {
  discord_user_id: "111", display_name: "Amira", tickets: 2, open_tickets: 1, orders: 1,
  paid: { EGP: "85.00", USD: "20.00" }, first_seen_at: "2026-12-01T10:00:00Z", last_seen_at: "2026-12-18T10:00:00Z",
};
const paged = <T,>(data: T[]) => ({ data, page: 1, page_size: 50, total: data.length, total_pages: 1 });

describe("CustomersPage", () => {
  it("lists customers with what they paid and searches by name or ID", async () => {
    vi.mocked(api.work.listCustomers).mockResolvedValue(paged([amira, { ...amira, discord_user_id: "222", display_name: null, paid: {} }]));
    render(<MemoryRouter><CustomersPage /></MemoryRouter>);
    const table = await screen.findByRole("table", { name: "Customers" });
    expect(within(table).getByRole("link", { name: "Amira" })).toHaveAttribute("href", "/customers/111");
    expect(within(table).getByText("85.00 EGP · 20.00 USD")).toBeInTheDocument();
    expect(within(table).getByRole("link", { name: "Discord user 222" })).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText("Search by name or Discord ID"), { target: { value: " ami " } });
    fireEvent.click(screen.getByRole("button", { name: "Search" }));
    await vi.waitFor(() => expect(api.work.listCustomers).toHaveBeenLastCalledWith("org-1", { page: 1, q: " ami " }));
  });
});

describe("CustomerPage", () => {
  const open = () => render(
    <MemoryRouter initialEntries={["/customers/111"]}>
      <Routes><Route path="/customers/:discordUserId" element={<CustomerPage />} /></Routes>
    </MemoryRouter>,
  );

  it("shows the totals, the customer's tickets and orders", async () => {
    vi.mocked(api.work.getCustomer).mockResolvedValue(amira);
    vi.mocked(api.tickets.search).mockResolvedValue(paged([
      { id: "t1", ticket_number: 7, title: "Where is my order?", status: "open", priority: "urgent", created_at: "2026-12-18T10:00:00Z" },
    ]) as never);
    vi.mocked(api.work.listOrders).mockResolvedValue(paged([
      { id: "o1", order_number: 3, title: "Gold pack", amount: "100.00", currency: "EGP", payment_status: "partially_paid", fulfillment_status: "new" },
    ]) as never);
    open();
    expect(await screen.findByRole("heading", { name: "Amira" })).toBeInTheDocument();
    expect(api.tickets.search).toHaveBeenCalledWith("org-1", expect.objectContaining({ opener_discord_user_id: "111" }));
    expect(api.work.listOrders).toHaveBeenCalledWith("org-1", expect.objectContaining({ customer_discord_user_id: "111" }));
    expect(await screen.findByRole("link", { name: "Where is my order?" })).toHaveAttribute("href", "/tickets/t1");
    expect(screen.getByRole("link", { name: "Gold pack" })).toHaveAttribute("href", "/orders/o1");
    expect(screen.getByText("85.00 EGP · 20.00 USD")).toBeInTheDocument();
  });

  it("says so when nobody with that ID is a customer here", async () => {
    vi.mocked(api.work.getCustomer).mockRejectedValue(
      new ApiRequestError(404, { code: "NOT_FOUND", message: "Customer not found", details: [] } as never));
    vi.mocked(api.tickets.search).mockResolvedValue(paged([]) as never);
    vi.mocked(api.work.listOrders).mockResolvedValue(paged([]) as never);
    open();
    expect(await screen.findByRole("heading", { name: "Customer not found" })).toBeInTheDocument();
  });
});
