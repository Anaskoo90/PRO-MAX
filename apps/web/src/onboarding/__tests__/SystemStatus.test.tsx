import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { ApiRequestError } from "@guilddesk/api-client";

vi.mock("../../api/apiClient", () => ({ api: { work: { opsStatus: vi.fn() } } }));

import { api } from "../../api/apiClient";
import { SystemStatus } from "../SystemStatus";

describe("SystemStatus", () => {
  it("shows a stopped bot and waiting replies as an alert", async () => {
    vi.mocked(api.work.opsStatus).mockResolvedValue({
      bot_last_seen_at: "2026-12-19T01:00:00Z", bot_ok: false, replies_waiting: 2,
      oldest_waiting_since: "2026-12-19T01:01:00Z", replies_failed_last_day: 1,
      open_alerts: { bot_down: "2026-12-19T01:05:00Z" }, server_errors_last_day: 0,
    });
    render(<SystemStatus orgId="org-1" />);
    const card = await screen.findByRole("alert");
    expect(card).toHaveTextContent("Discord bot: Not responding");
    expect(card).toHaveTextContent("Replies waiting for Discord: 2");
    expect(card).toHaveTextContent("Replies that failed (last 24 hours): 1");
  });

  it("shows server errors, and says when they are happening now", async () => {
    vi.mocked(api.work.opsStatus).mockResolvedValue({
      bot_last_seen_at: "2026-12-19T01:00:00Z", bot_ok: true, replies_waiting: 0, oldest_waiting_since: null,
      replies_failed_last_day: 0, open_alerts: { server_errors: "2026-12-19T01:05:00Z" }, server_errors_last_day: 7,
    });
    render(<SystemStatus orgId="org-1" />);
    const card = await screen.findByRole("alert");
    expect(card).toHaveTextContent("Server errors (last 24 hours): 7 · happening now");
  });

  it("is quiet when all is well, and hidden from people who aren't managers", async () => {
    vi.mocked(api.work.opsStatus).mockResolvedValueOnce({
      bot_last_seen_at: "2026-12-19T01:00:00Z", bot_ok: true, replies_waiting: 0, oldest_waiting_since: null,
      replies_failed_last_day: 0, open_alerts: {}, server_errors_last_day: 0,
    });
    const { unmount } = render(<SystemStatus orgId="org-1" />);
    expect(await screen.findByText("Working")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    unmount();

    vi.mocked(api.work.opsStatus).mockRejectedValueOnce(new ApiRequestError(403, { code: "FORBIDDEN", message: "no", details: [] } as never));
    const { container } = render(<SystemStatus orgId="org-1" />);
    await new Promise((r) => setTimeout(r, 0));
    expect(container).toBeEmptyDOMElement();
  });
});
