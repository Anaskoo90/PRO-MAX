import type { ApiClient } from "./client";
import type { PagedResponse } from "./types";

// Mirrors app.ticket_system.presentation.schemas.TicketListItemResponse and
// the GET /organizations/{org_id}/tickets query params (status,
// claimed_by_discord_user_id, sort, page, page_size).

export interface TicketListItem {
  id: string;
  /** The ticket category it was opened in (set for tickets opened from the Discord panel). */
  category_id?: string | null;
  ticket_number: number;
  title: string;
  status: string;
  discord_channel_id: string;
  opener_discord_user_id: string | null;
  claimed_by_discord_user_id: string | null;
  created_at: string;
  closed_at: string | null;
  priority?: TicketPriority;
  /** Set while the ticket is escalated: the member asked to look at it. */
  escalated_to_user_id?: string | null;
}

export type TicketPriority = "low" | "normal" | "high" | "urgent";
export const TICKET_PRIORITIES: TicketPriority[] = ["low", "normal", "high", "urgent"];

export interface TicketSearchParams {
  page?: number;
  page_size?: number;
  status?: string;
  claimed_by_discord_user_id?: string;
  priority?: TicketPriority;
  /** Only tickets escalated to the signed-in member. */
  escalated_to_me?: boolean;
  /** Only tickets this customer (Discord user) opened. */
  opener_discord_user_id?: string;
  /** e.g. "-created_at", "-priority" (most urgent first) — see _TICKET_SORT_FIELDS on the backend. */
  sort?: string;
}

export function createTicketsApi(client: ApiClient) {
  return {
    async search(orgId: string, params: TicketSearchParams = {}): Promise<PagedResponse<TicketListItem>> {
      const query = new URLSearchParams();
      if (params.page !== undefined) query.set("page", String(params.page));
      if (params.page_size !== undefined) query.set("page_size", String(params.page_size));
      if (params.status) query.set("status", params.status);
      if (params.claimed_by_discord_user_id) {
        query.set("claimed_by_discord_user_id", params.claimed_by_discord_user_id);
      }
      if (params.priority) query.set("priority", params.priority);
      if (params.escalated_to_me) query.set("escalated_to", "me");
      if (params.opener_discord_user_id) query.set("opener_discord_user_id", params.opener_discord_user_id);
      if (params.sort) query.set("sort", params.sort);

      const queryString = query.toString();
      return client.get<PagedResponse<TicketListItem>>(
        `/api/v1/organizations/${orgId}/tickets${queryString ? `?${queryString}` : ""}`,
      );
    },
  };
}

// Ticket detail, conversation and attachments (GET /organizations/{org_id}/tickets/{id}...).
export interface TicketDetail extends TicketListItem {
  org_id: string;
  discord_guild_id: string;
  category_id: string | null;
  opener_user_id: string | null;
  claimed_by_user_id: string | null;
  closed_by_discord_user_id: string | null;
  closed_by_user_id: string | null;
  resolved_at?: string | null;
  resolved_by_discord_user_id?: string | null;
  resolved_by_user_id?: string | null;
  escalated_at?: string | null;
  escalated_by_user_id?: string | null;
  escalation_reason?: string | null;
}

export interface TicketMessage {
  id: string;
  ticket_id: string;
  body: string;
  author_discord_user_id: string | null;
  author_user_id: string | null;
  discord_message_id: string | null;
  is_internal: boolean;
  created_at: string;
  /** A reply written on the website: "pending" until the bot posts it in Discord, then "sent", or "failed". */
  delivery_status?: "pending" | "sent" | "failed" | null;
}

/** One thing that happened to a ticket or one of its orders (see GET …/tickets/{id}/timeline). */
export interface TicketTimelineEntry {
  occurred_at: string;
  action: string;
  /** The GuildDesk member who did it; null when it was done in Discord. */
  actor_user_id: string | null;
  details: Record<string, unknown>;
}

export interface TicketPanel {
  discord_guild_id: string;
  discord_channel_id: string;
  discord_message_id: string;
  posted_at: string;
}

export interface TicketAttachment {
  id: string;
  ticket_id: string;
  filename: string;
  content_type: string;
  size_bytes: number;
  uploaded_by_discord_user_id: string | null;
  uploaded_by_user_id: string | null;
  created_at: string;
}

export interface TicketCategory {
  id: string;
  org_id: string;
  discord_guild_id: string;
  name: string;
  discord_category_channel_id: string;
  staff_discord_role_ids: string[];
  is_active: boolean;
  /** Bumped on every edit; send it back as `expected_version` so a stale edit gets 409. */
  version: number;
}

export function createTicketDetailApi(client: ApiClient) {
  const base = (orgId: string, ticketId: string) => `/api/v1/organizations/${orgId}/tickets/${ticketId}`;
  return {
    async get(orgId: string, ticketId: string): Promise<TicketDetail> {
      const response = await client.get<{ data: TicketDetail }>(base(orgId, ticketId));
      return response.data;
    },

    /** Every message of the ticket, oldest first (the API pages at 100; this follows the pages). */
    async listAllMessages(orgId: string, ticketId: string): Promise<TicketMessage[]> {
      const all: TicketMessage[] = [];
      for (let page = 1; ; page += 1) {
        const result = await client.get<PagedResponse<TicketMessage>>(
          `${base(orgId, ticketId)}/messages?page=${page}&page_size=100`,
        );
        all.push(...result.data);
        if (page >= result.total_pages || result.data.length === 0) return all;
      }
    },

    /** Reply to the customer: the bot posts it in the ticket's Discord channel. */
    async reply(orgId: string, ticketId: string, body: string): Promise<TicketMessage> {
      const response = await client.post<{ data: TicketMessage }>(`${base(orgId, ticketId)}/messages`, {
        body,
        is_internal: false,
      });
      return response.data;
    },

    /** Send a reply that didn't reach Discord again. */
    async retryDelivery(orgId: string, ticketId: string, messageId: string): Promise<TicketMessage> {
      const response = await client.post<{ data: TicketMessage }>(
        `${base(orgId, ticketId)}/messages/${messageId}/retry-delivery`,
      );
      return response.data;
    },

    async listAttachments(orgId: string, ticketId: string): Promise<TicketAttachment[]> {
      const response = await client.get<{ data: TicketAttachment[] }>(`${base(orgId, ticketId)}/attachments`);
      return response.data;
    },

    /** Display names the bot has seen for these Discord user IDs (unknown IDs are left out). */
    async discordNames(orgId: string, discordUserIds: string[]): Promise<Record<string, string>> {
      const ids = [...new Set(discordUserIds)].slice(0, 100);
      if (ids.length === 0) return {};
      const response = await client.get<{ data: Record<string, string> }>(
        `/api/v1/organizations/${orgId}/discord-member-names?ids=${encodeURIComponent(ids.join(","))}`,
      );
      return response.data;
    },

    /** What happened to the ticket and its orders, oldest first. */
    async timeline(orgId: string, ticketId: string): Promise<TicketTimelineEntry[]> {
      const response = await client.get<{ data: TicketTimelineEntry[] }>(`${base(orgId, ticketId)}/timeline`);
      return response.data;
    },

    async setPriority(orgId: string, ticketId: string, priority: TicketPriority): Promise<TicketDetail> {
      const response = await client.put<{ data: TicketDetail }>(`${base(orgId, ticketId)}/priority`, { priority });
      return response.data;
    },

    /** Ask a member to look at this ticket; they get an in-app notification. */
    async escalate(orgId: string, ticketId: string, toUserId: string, reason: string): Promise<TicketDetail> {
      const response = await client.post<{ data: TicketDetail }>(`${base(orgId, ticketId)}/escalation`, {
        to_user_id: toUserId,
        reason,
      });
      return response.data;
    },

    /** The escalation was dealt with. */
    async clearEscalation(orgId: string, ticketId: string): Promise<TicketDetail> {
      const response = await client.delete<{ data: TicketDetail }>(`${base(orgId, ticketId)}/escalation`);
      return response.data;
    },

    /** Mark the ticket solved (from open or claimed); its Discord channel stays open. */
    async resolve(orgId: string, ticketId: string): Promise<TicketDetail> {
      const response = await client.post<{ data: TicketDetail }>(`${base(orgId, ticketId)}/resolve`, {});
      return response.data;
    },

    /** Undo a resolve: back to claimed if someone holds it, else open. */
    async reopen(orgId: string, ticketId: string): Promise<TicketDetail> {
      const response = await client.post<{ data: TicketDetail }>(`${base(orgId, ticketId)}/reopen`, {});
      return response.data;
    },

    /** The attachment's bytes, fetched with the caller's own authorization. */
    downloadAttachment(orgId: string, ticketId: string, attachmentId: string): Promise<Blob> {
      return client.getBlob(`${base(orgId, ticketId)}/attachments/${attachmentId}/content`);
    },
  };
}

export function createTicketCategoriesApi(client: ApiClient) {
  return {
    /** Where the bot posted this organization's ticket panels, newest first. */
    async listPanels(orgId: string): Promise<TicketPanel[]> {
      const response = await client.get<{ data: TicketPanel[] }>(`/api/v1/organizations/${orgId}/ticket-panels`);
      return response.data;
    },

    async listForGuild(orgId: string, discordGuildId: string, includeInactive = true): Promise<TicketCategory[]> {
      const query = new URLSearchParams({ discord_guild_id: discordGuildId });
      if (includeInactive) query.set("include_inactive", "true");
      const response = await client.get<{ data: TicketCategory[] }>(
        `/api/v1/organizations/${orgId}/ticket-categories?${query.toString()}`,
      );
      return response.data;
    },

    async update(
      orgId: string,
      categoryId: string,
      change: { name?: string; is_active?: boolean; expected_version?: number },
    ): Promise<TicketCategory> {
      const response = await client.patch<{ data: TicketCategory }>(
        `/api/v1/organizations/${orgId}/ticket-categories/${categoryId}`,
        change,
      );
      return response.data;
    },
  };
}
