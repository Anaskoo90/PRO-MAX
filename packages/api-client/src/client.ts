import type { ErrorDetail, ErrorResponse } from "./types";

export class ApiRequestError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: ErrorDetail[];

  constructor(status: number, body: ErrorResponse) {
    super(body.message);
    this.name = "ApiRequestError";
    this.status = status;
    this.code = body.code;
    this.details = body.details;
  }
}

export type AccessTokenProvider = () => string | null;

/** Header that opts a request into browser-session (cookie) mode on the backend. */
export const AUTH_MODE_HEADER = "X-GuildDesk-Auth";

export interface ApiClientOptions {
  baseUrl: string;
  getAccessToken?: AccessTokenProvider;
  /**
   * "cookie": browser-session mode. The backend keeps the refresh token in an HttpOnly cookie
   * (scoped to /api/v1/auth) and never returns it in a body; requests carry the opt-in header and
   * credentials so the browser sends and stores that cookie. "body" (default): the refresh token
   * travels in JSON, for non-browser clients.
   */
  authMode?: "cookie" | "body";
  /**
   * Called once when a request is answered 401: should obtain a new access token (refresh) and
   * resolve true if the request can be retried. Never called for requests sent with skipAuthRetry.
   */
  onUnauthorized?: () => Promise<boolean>;
}

export interface RequestOptions {
  /** Do not try to refresh-and-retry on 401 (authentication endpoints themselves). */
  skipAuthRetry?: boolean;
}

/** Thin fetch wrapper: attaches the bearer token, parses the standard
 * DataResponse/PagedResponse envelope, and turns a non-2xx ErrorResponse
 * into a typed ApiRequestError instead of a bare failed Response. */
export class ApiClient {
  private readonly baseUrl: string;
  private readonly getAccessToken?: AccessTokenProvider;
  private readonly authMode: "cookie" | "body";
  private onUnauthorized?: () => Promise<boolean>;

  constructor(options: ApiClientOptions) {
    this.baseUrl = options.baseUrl.replace(/\/$/, "");
    this.getAccessToken = options.getAccessToken;
    this.authMode = options.authMode ?? "body";
    this.onUnauthorized = options.onUnauthorized;
  }

  get usesCookieSessions(): boolean {
    return this.authMode === "cookie";
  }

  setUnauthorizedHandler(handler: (() => Promise<boolean>) | undefined): void {
    this.onUnauthorized = handler;
  }

  async request<T>(path: string, init: RequestInit = {}, options: RequestOptions = {}): Promise<T> {
    const response = await this.send(path, init);
    if (response.status === 401 && !options.skipAuthRetry && this.onUnauthorized) {
      // The access token expired (or was revoked): refresh once, then retry once.
      if (await this.onUnauthorized()) {
        return this.parse<T>(await this.send(path, init));
      }
    }
    return this.parse<T>(response);
  }

  private async send(path: string, init: RequestInit): Promise<Response> {
    const headers = new Headers(init.headers);
    if (init.body !== undefined) {
      headers.set("Content-Type", "application/json");
    }
    const token = this.getAccessToken?.();
    if (token) {
      headers.set("Authorization", `Bearer ${token}`);
    }
    const cookieMode = this.authMode === "cookie";
    if (cookieMode) {
      headers.set(AUTH_MODE_HEADER, "cookie");
    }
    return fetch(`${this.baseUrl}${path}`, {
      ...init,
      headers,
      ...(cookieMode ? { credentials: "include" as RequestCredentials } : {}),
    });
  }

  private async parse<T>(response: Response): Promise<T> {
    if (response.status === 204) {
      return undefined as T;
    }

    const body = (await response.json()) as unknown;

    if (!response.ok) {
      throw new ApiRequestError(response.status, body as ErrorResponse);
    }

    return body as T;
  }

  get<T>(path: string, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { method: "GET" }, options);
  }

  post<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T> {
    return this.request<T>(
      path,
      { method: "POST", body: body === undefined ? undefined : JSON.stringify(body) },
      options,
    );
  }

  put<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { method: "PUT", body: body === undefined ? undefined : JSON.stringify(body) }, options);
  }

  patch<T>(path: string, body?: unknown, options?: RequestOptions): Promise<T> {
    return this.request<T>(
      path,
      { method: "PATCH", body: body === undefined ? undefined : JSON.stringify(body) },
      options,
    );
  }

  delete<T>(path: string, options?: RequestOptions): Promise<T> {
    return this.request<T>(path, { method: "DELETE" }, options);
  }
}
