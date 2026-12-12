import type { ApiClient } from "./client";
import type { DataResponse } from "./types";

// Mirrors app.identity.presentation.schemas — LoginRequest, TokenResponse,
// MfaChallengeResponse, VerifyMfaChallengeRequest, UserProfileResponse.

// The web dashboard authenticates with org_slug (Phase 2B) rather than the
// raw Organization UUID; exactly one of org_id/org_slug must be set,
// mirroring LoginRequest's own validator on the backend.
export type LoginRequest =
  | { org_slug: string; org_id?: never; email: string; password: string; remember_me?: boolean }
  | { org_id: string; org_slug?: never; email: string; password: string; remember_me?: boolean };

export interface TokenResponse {
  access_token: string;
  /** null in cookie mode: the refresh token is then only in the HttpOnly cookie. */
  refresh_token: string | null;
  token_type: string;
  expires_in_seconds: number;
}

export interface MfaChallenge {
  mfa_required: true;
  mfa_challenge_token: string;
  available_factors: string[];
}

export type LoginResult =
  | { kind: "tokens"; tokens: TokenResponse }
  | { kind: "mfa_challenge"; challenge: MfaChallenge };

export interface VerifyMfaChallengeRequest {
  challenge_token: string;
  code: string;
  remember_me?: boolean;
}

export interface RegisterOrganizationInput {
  orgName: string;
  slug: string;
  ownerEmail: string;
  ownerPassword: string;
  ownerDisplayName: string;
}

export interface RegisteredOrganization {
  id: string;
  name: string;
  slug: string;
  status: string;
}

export interface UserProfile {
  id: string;
  org_id: string;
  email: string;
  display_name: string;
  status: string;
  mfa_enabled: boolean;
  /** Optional handle, unique within the organization (lower case); absent on older API versions. */
  username?: string | null;
}

export interface Session {
  id: string;
  device_label: string;
  ip_address: string;
  created_at: string;
  expires_at: string;
  is_current: boolean;
}

export interface TotpEnrollment {
  factor_id: string;
  secret: string;
  provisioning_uri: string;
}

export interface RecoveryCodes {
  recovery_codes: string[];
}

function isMfaChallenge(result: TokenResponse | MfaChallenge): result is MfaChallenge {
  return "mfa_challenge_token" in result;
}

export function createAuthApi(client: ApiClient) {
  return {
    /** POST /auth/login returns either a TokenResponse (no MFA needed) or a
     * MfaChallengeResponse (caller must then call verifyMfaChallenge) — the
     * backend distinguishes these by shape, not HTTP status, so the client
     * mirrors that with a discriminated union rather than throwing. */
    async login(request: LoginRequest): Promise<LoginResult> {
      const result = await client.post<TokenResponse | MfaChallenge>("/api/v1/auth/login", request, {
        skipAuthRetry: true,
      });
      if (isMfaChallenge(result)) {
        return { kind: "mfa_challenge", challenge: result };
      }
      return { kind: "tokens", tokens: result };
    },

    async verifyMfaChallenge(request: VerifyMfaChallengeRequest): Promise<TokenResponse> {
      const response = await client.post<DataResponse<TokenResponse>>("/api/v1/auth/mfa/verify", request, {
        skipAuthRetry: true,
      });
      return response.data;
    },

    /** Rotates the refresh token. In cookie mode call it without an argument (the cookie carries
     * the token); passing one there migrates an old stored token into the cookie. */
    async refresh(refreshToken?: string): Promise<TokenResponse> {
      const response = await client.post<DataResponse<TokenResponse>>(
        "/api/v1/auth/refresh",
        refreshToken === undefined ? {} : { refresh_token: refreshToken },
        { skipAuthRetry: true },
      );
      return response.data;
    },

    async logout(refreshToken?: string): Promise<void> {
      await client.post<void>(
        "/api/v1/auth/logout",
        refreshToken === undefined ? {} : { refresh_token: refreshToken },
        { skipAuthRetry: true },
      );
    },

    async getMyProfile(): Promise<UserProfile> {
      const response = await client.get<DataResponse<UserProfile>>("/api/v1/users/me");
      return response.data;
    },

    /** PUT /users/me/username - 409 if another account in the organization has it. */
    async changeUsername(username: string): Promise<UserProfile> {
      const response = await client.put<DataResponse<UserProfile>>("/api/v1/users/me/username", { username });
      return response.data;
    },

    /** POST /users/me/email/change - sends a confirmation link to the NEW address; the email
     *  does not change until confirmEmailChange succeeds. */
    async requestEmailChange(newEmail: string, currentPassword: string): Promise<void> {
      await client.post<void>("/api/v1/users/me/email/change", {
        new_email: newEmail,
        current_password: currentPassword,
      });
    },

    async confirmEmailChange(token: string): Promise<UserProfile> {
      const response = await client.post<DataResponse<UserProfile>>("/api/v1/users/me/email/change/confirm", {
        token,
      });
      return response.data;
    },

    /** POST /auth/email/resend-verification - public, for someone who cannot sign in yet.
     *  Always succeeds the same way; it never says whether the account exists. */
    async requestVerificationEmail(orgSlug: string, email: string): Promise<void> {
      await client.post<void>("/api/v1/auth/email/resend-verification", { org_slug: orgSlug, email });
    },

    /** POST /users/me/email/verify - the emailed token is the credential; no login needed. */
    async verifyEmail(token: string): Promise<void> {
      await client.post<void>("/api/v1/users/me/email/verify", { token });
    },

    /** POST /auth/organizations/find - public; emails the organizations of that address to the
     *  address itself. Always succeeds the same way. */
    async findMyOrganizations(email: string): Promise<void> {
      await client.post<void>("/api/v1/auth/organizations/find", { email });
    },

    /** POST /organizations/register - public sign-up: creates the organization and its owner,
     * who must verify their email before signing in. */
    async registerOrganization(input: RegisterOrganizationInput): Promise<RegisteredOrganization> {
      const response = await client.post<{ data: RegisteredOrganization }>(
        "/api/v1/organizations/register",
        {
          org_name: input.orgName,
          slug: input.slug,
          owner_email: input.ownerEmail,
          owner_password: input.ownerPassword,
          owner_display_name: input.ownerDisplayName,
        },
        { skipAuthRetry: true },
      );
      return response.data;
    },

    /** POST /invitations/accept - public; the emailed token is the only credential. */
    async acceptInvitation(token: string, password: string, displayName: string): Promise<UserProfile> {
      const response = await client.post<{ data: UserProfile }>(
        "/api/v1/invitations/accept",
        { token, password, display_name: displayName },
        { skipAuthRetry: true },
      );
      return response.data;
    },

    /** POST /auth/password/forgot - public; always succeeds the same way. */
    async requestPasswordReset(orgSlug: string, email: string): Promise<void> {
      await client.post<void>("/api/v1/auth/password/forgot", { org_slug: orgSlug, email });
    },

    /** POST /auth/password/reset - sets the new password and ends every login of the account. */
    async resetPassword(token: string, newPassword: string): Promise<void> {
      await client.post<void>("/api/v1/auth/password/reset", { token, new_password: newPassword });
    },

    /** POST /users/me/password/change - ends every other login of the account. */
    async changePassword(currentPassword: string, newPassword: string): Promise<void> {
      await client.post<void>("/api/v1/users/me/password/change", {
        current_password: currentPassword,
        new_password: newPassword,
      });
    },

    async startTotpEnrollment(): Promise<TotpEnrollment> {
      const response = await client.post<DataResponse<TotpEnrollment>>("/api/v1/users/me/mfa/totp/enroll");
      return response.data;
    },

    async confirmTotpEnrollment(factorId: string, code: string): Promise<RecoveryCodes> {
      const response = await client.post<DataResponse<RecoveryCodes>>("/api/v1/users/me/mfa/totp/confirm", {
        factor_id: factorId,
        code,
      });
      return response.data;
    },

    async regenerateRecoveryCodes(code: string): Promise<RecoveryCodes> {
      const response = await client.post<DataResponse<RecoveryCodes>>(
        "/api/v1/users/me/mfa/recovery-codes/regenerate",
        { code },
      );
      return response.data;
    },

    async disableMfa(code: string): Promise<void> {
      await client.post<void>("/api/v1/users/me/mfa/disable", { code });
    },

    async listSessions(): Promise<Session[]> {
      const response = await client.get<DataResponse<Session[]>>("/api/v1/auth/sessions");
      return response.data;
    },

    async revokeSession(sessionId: string): Promise<void> {
      await client.delete<void>(`/api/v1/auth/sessions/${sessionId}`);
    },
  };
}
