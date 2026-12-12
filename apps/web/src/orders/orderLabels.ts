export const PAYMENT_LABELS: Record<string, string> = {
  pending: "Payment pending",
  received: "Paid",
  refunded: "Refunded",
};

export const FULFILLMENT_LABELS: Record<string, string> = {
  new: "New",
  in_progress: "In progress",
  delivered: "Delivered",
  cancelled: "Cancelled",
};

/** "25.50 USD" in the browser's number format, without converting through a float. */
export function formatMoney(amount: string, currency: string): string {
  const [whole, fraction = "00"] = amount.split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${grouped}.${fraction.padEnd(2, "0")} ${currency}`;
}
