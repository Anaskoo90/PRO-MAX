import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("../../api/apiClient", () => ({
  api: {
    work: {
      listTaskLinks: vi.fn(),
      addTaskLink: vi.fn(),
      removeTaskLink: vi.fn(),
      listOrders: vi.fn(),
    },
    tickets: { search: vi.fn() },
  },
}));

import { api } from "../../api/apiClient";
import { TaskLinks } from "../TaskLinks";

const LINK = { id: "l1", task_id: "task-1", kind: "order", target_id: "o1", title: "#3 Logo", created_at: "2026-12-12T10:00:00Z" };
const page = (data: unknown[]) => ({ data, total: data.length, page: 1, page_size: 100, total_pages: 1 });

beforeEach(() => {
  vi.mocked(api.work.listTaskLinks).mockReset().mockResolvedValue([LINK] as never);
  vi.mocked(api.work.addTaskLink).mockReset().mockResolvedValue(LINK as never);
  vi.mocked(api.work.removeTaskLink).mockReset().mockResolvedValue(undefined as never);
  vi.mocked(api.work.listOrders).mockReset().mockResolvedValue(
    page([{ id: "o1", order_number: 3, title: "Logo" }, { id: "o2", order_number: 4, title: "Banner" }]) as never,
  );
  vi.mocked(api.tickets.search).mockReset().mockResolvedValue(page([{ id: "t7", ticket_number: 7, title: "Need a logo" }]) as never);
});

function renderLinks(canManage = true) {
  return render(
    <MemoryRouter>
      <TaskLinks taskId="task-1" orgId="org-1" canManage={canManage} />
    </MemoryRouter>,
  );
}

describe("TaskLinks", () => {
  it("shows linked orders with a link to them and offers only unlinked ones", async () => {
    renderLinks();
    const link = await screen.findByRole("link", { name: "#3 Logo" });
    expect(link).toHaveAttribute("href", "/orders/o1");
    const form = screen.getByRole("form", { name: "Add a link" });
    const which = within(form).getByLabelText("Which one");
    await waitFor(() => expect(within(which).getByRole("option", { name: "#4 Banner" })).toBeInTheDocument());
    expect(within(which).queryByRole("option", { name: "#3 Logo" })).toBeNull();
  });

  it("links a ticket", async () => {
    renderLinks();
    await screen.findByRole("link", { name: "#3 Logo" });
    const form = screen.getByRole("form", { name: "Add a link" });
    await userEvent.selectOptions(within(form).getByLabelText("Link to"), "ticket");
    const which = within(form).getByLabelText("Which one");
    await waitFor(() => expect(within(which).getByRole("option", { name: "#7 Need a logo" })).toBeInTheDocument());
    await userEvent.selectOptions(which, "t7");
    await userEvent.click(within(form).getByRole("button", { name: "Add link" }));
    expect(api.work.addTaskLink).toHaveBeenCalledWith("task-1", "ticket", "t7");
  });

  it("removes a link", async () => {
    renderLinks();
    await userEvent.click(await screen.findByRole("button", { name: "Remove link #3 Logo" }));
    expect(api.work.removeTaskLink).toHaveBeenCalledWith("l1");
  });

  it("is read-only for people who cannot manage the task", async () => {
    renderLinks(false);
    await screen.findByRole("link", { name: "#3 Logo" });
    expect(screen.queryByRole("form", { name: "Add a link" })).toBeNull();
    expect(screen.queryByRole("button", { name: /Remove link/ })).toBeNull();
    expect(api.work.listOrders).not.toHaveBeenCalled();
  });
});
