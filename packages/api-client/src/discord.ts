import type { ApiClient } from "./client";

// Mirrors app.discord_integration.presentation.schemas (SetupTokenResponse, GuildLinkResponse).

export interface DiscordSetupCode {
  /** One-time code the server admin enters in Discord with /guilddesk-setup. Shown once. */
  raw_code: string;
  /** Link that adds the GuildDesk bot to a Discord server. */
  invite_url: string;
  expires_at: string;
}

export interface DiscordGuildLink {
  id: string;
  org_id: string;
  discord_guild_id: string;
  discord_guild_name: string;
  status: string;
  linked_by_user_id: string;
  linked_at: string;
  revoked_at: string | null;
}

export function createDiscordApi(client: ApiClient) {
  return {
    async createSetupCode(orgId: string): Promise<DiscordSetupCode> {
      const response = await client.post<{ data: DiscordSetupCode }>(`/api/v1/organizations/${orgId}/discord/setup-token`);
      return response.data;
    },

    async listGuildLinks(orgId: string): Promise<DiscordGuildLink[]> {
      const response = await client.get<{ data: DiscordGuildLink[] }>(`/api/v1/organizations/${orgId}/discord/guild-links`);
      return response.data;
    },

    async unlink(orgId: string, guildLinkId: string): Promise<void> {
      await client.delete<void>(`/api/v1/organizations/${orgId}/discord/guild-links/${guildLinkId}`);
    },
  };
}
