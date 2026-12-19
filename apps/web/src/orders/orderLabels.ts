export const PAYMENT_LABELS: Record<string, string> = {
  pending: "Payment pending",
  partially_paid: "Partly paid",
  received: "Paid",
  refunded: "Refunded",
};

export const METHOD_LABELS: Record<string, string> = {
  cash: "Cash",
  bank_transfer: "Bank transfer",
  card: "Card",
  wallet: "Mobile wallet",
  paypal: "PayPal",
  crypto: "Crypto",
  other: "Other",
};

export const FULFILLMENT_LABELS: Record<string, string> = {
  new: "New",
  in_progress: "In progress",
  delivered: "Delivered",
  cancelled: "Cancelled",
};

/** "25.50 USD" in the browser's number format, without converting through a float. */
export function formatMoney(amount: string, currency: string): string {
  const negative = amount.startsWith("-");
  const [whole, fraction = "00"] = (negative ? amount.slice(1) : amount).split(".");
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${negative ? "−" : ""}${grouped}.${fraction.padEnd(2, "0")} ${currency}`;
}
