import { ApiClient, type ApiClientOptions } from "./client";
import { createAuthApi } from "./auth";
import { createInvitationsApi } from "./invitations";
import { createOrganizationsApi } from "./organizations";
import { createRolesApi } from "./roles";
import { createTicketCategoriesApi, createTicketDetailApi, createTicketsApi } from "./tickets";
import { createDiscordApi } from "./discord";
import { createWorkApi } from "./work";

export * from "./types";
export * from "./client";
export * from "./auth";
export * from "./invitations";
export * from "./organizations";
export * from "./roles";
export * from "./tickets";
export * from "./discord";
export * from "./work";

export function createApiClient(options: ApiClientOptions) {
  const client = new ApiClient(options);
  return {
    client,
    auth: createAuthApi(client),
    invitations: createInvitationsApi(client),
    organizations: createOrganizationsApi(client),
    roles: createRolesApi(client),
    tickets: createTicketsApi(client),
    ticketDetail: createTicketDetailApi(client),
    ticketCategories: createTicketCategoriesApi(client),
    discord: createDiscordApi(client),
    work: createWorkApi(client),
  };
}

export type GuildDeskApi = ReturnType<typeof createApiClient>;
