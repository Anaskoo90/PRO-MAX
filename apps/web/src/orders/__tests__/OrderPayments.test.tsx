import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Order, OrderPayment } from "@guilddesk/api-client";

vi.mock("../../api/apiClient", () => ({
  api: { work: { listOrderPayments: vi.fn(), recordOrderPayment: vi.fn(), voidOrderPayment: vi.fn() } },
}));

import { api } from "../../api/apiClient";
import { OrderPayments } from "../OrderPayments";
import { formatMoney } from "../orderLabels";

const ORDER: Order = {
  id: "o1", order_number: 4, ticket_id: null, customer_discord_user_id: null, title: "Logo", amount: "1000.00",
  currency: "EGP", payment_status: "partially_paid", fulfillment_status: "new", assignee_user_id: "m1", notes: "",
  created_by_user_id: "u1", created_at: "2026-12-19T10:00:00Z", updated_at: "2026-12-19T10:00:00Z",
  amount_paid: "400.00",
};
const FIRST: OrderPayment = {
  id: "p1", order_id: "o1", kind: "payment", amount: "400.00", currency: "EGP", method: "bank_transfer",
  reference: "TRX-99", recorded_by_user_id: "u1", recorded_at: "2026-12-19T10:01:00Z", commission_amount: "40.00",
  commission_currency: "EGP", voided_at: null,
};

beforeEach(() => {
  vi.mocked(api.work.listOrderPayments).mockReset().mockResolvedValue([FIRST]);
  vi.mocked(api.work.recordOrderPayment).mockReset();
  vi.mocked(api.work.voidOrderPayment).mockReset();
});

describe("OrderPayments", () => {
  it("shows what was paid, what is left, and each entry with its method, reference and commission", async () => {
    render(<OrderPayments orgId="org-1" order={ORDER} members={[]} onOrderChange={vi.fn()} />);
    expect(screen.getByLabelText("Paid so far")).toHaveTextContent("Paid 400.00 EGP of 1,000.00 EGP · Left to pay 600.00 EGP");
    const row = await screen.findByRole("row", { name: /TRX-99/ });
    expect(row).toHaveTextContent("Bank transfer");
    expect(row).toHaveTextContent("40.00 EGP");
  });

  it("records a refund with its method and reference and hands back the updated order", async () => {
    const onOrderChange = vi.fn();
    const refunded = { ...ORDER, amount_paid: "150.00" };
    vi.mocked(api.work.recordOrderPayment).mockResolvedValue({ order: refunded, payment: { ...FIRST, id: "p2", kind: "refund" } });
    render(<OrderPayments orgId="org-1" order={ORDER} members={[]} onOrderChange={onOrderChange} />);
    const form = screen.getByRole("form", { name: "Record a payment" });
    await userEvent.selectOptions(within(form).getByLabelText("Type"), "refund");
    await userEvent.type(within(form).getByLabelText("Amount"), "250");
    await userEvent.selectOptions(within(form).getByLabelText("Method"), "wallet");
    await userEvent.type(within(form).getByLabelText("Reference"), "VF-1");
    await userEvent.click(within(form).getByRole("button", { name: "Record refund" }));
    expect(api.work.recordOrderPayment).toHaveBeenCalledWith("org-1", "o1", {
      kind: "refund", amount: "250", method: "wallet", reference: "VF-1" });
    expect(onOrderChange).toHaveBeenCalledWith(refunded);
  });

  it("won't send an amount with more than two decimals, and voids an entry", async () => {
    vi.mocked(api.work.voidOrderPayment).mockResolvedValue({ order: ORDER, payment: { ...FIRST, voided_at: "x" } });
    render(<OrderPayments orgId="org-1" order={ORDER} members={[]} onOrderChange={vi.fn()} />);
    const form = screen.getByRole("form", { name: "Record a payment" });
    await userEvent.type(within(form).getByLabelText("Amount"), "10.555");
    expect(within(form).getByRole("button", { name: "Record payment" })).toBeDisabled();
    await userEvent.click(await screen.findByRole("button", { name: "Void" }));
    expect(api.work.voidOrderPayment).toHaveBeenCalledWith("org-1", "o1", "p1");
  });

  it("formats a negative commission", () => {
    expect(formatMoney("-25.00", "EGP")).toBe("−25.00 EGP");
    expect(formatMoney("1234567.5", "EGP")).toBe("1,234,567.50 EGP");
  });
});
