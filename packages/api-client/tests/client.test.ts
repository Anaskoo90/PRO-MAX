import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient, ApiRequestError } from "../src/client";

function mockFetchOnce(response: { status: number; body?: unknown }) {
  const fetchMock = vi.fn().mockResolvedValue({
    status: response.status,
    ok: response.status >= 200 && response.status < 300,
    json: async () => response.body,
  } as Response);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("ApiClient", () => {
  it("attaches a bearer token from the access token provider", async () => {
    const fetchMock = mockFetchOnce({ status: 200, body: { ok: true } });
    const client = new ApiClient({ baseUrl: "http://api.test", getAccessToken: () => "token-123" });

    await client.get("/api/v1/whoami");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = init.headers as Headers;
    expect(headers.get("Authorization")).toBe("Bearer token-123");
  });

  it("omits the Authorization header when there is no access token", async () => {
    const fetchMock = mockFetchOnce({ status: 200, body: { ok: true } });
    const client = new ApiClient({ baseUrl: "http://api.test", getAccessToken: () => null });

    await client.get("/api/v1/whoami");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    const headers = init.headers as Headers;
    expect(headers.has("Authorization")).toBe(false);
  });

  it("returns the parsed JSON body on success", async () => {
    mockFetchOnce({ status: 200, body: { data: { id: "1" } } });
    const client = new ApiClient({ baseUrl: "http://api.test" });

    const result = await client.get<{ data: { id: string } }>("/api/v1/things");

    expect(result).toEqual({ data: { id: "1" } });
  });

  it("returns undefined for a 204 No Content response", async () => {
    mockFetchOnce({ status: 204 });
    const client = new ApiClient({ baseUrl: "http://api.test" });

    const result = await client.post<void>("/api/v1/logout", { refresh_token: "x" });

    expect(result).toBeUndefined();
  });

  it("throws an ApiRequestError built from the standard error envelope on a non-2xx response", async () => {
    mockFetchOnce({
      status: 403,
      body: { code: "FORBIDDEN", message: "Not allowed", correlation_id: "abc", details: [] },
    });
    const client = new ApiClient({ baseUrl: "http://api.test" });

    await expect(client.get("/api/v1/secret")).rejects.toSatisfy((error: unknown) => {
      expect(error).toBeInstanceOf(ApiRequestError);
      const apiError = error as ApiRequestError;
      expect(apiError.status).toBe(403);
      expect(apiError.code).toBe("FORBIDDEN");
      expect(apiError.message).toBe("Not allowed");
      return true;
    });
  });

  it("sends a DELETE request and returns undefined for a 204 response", async () => {
    const fetchMock = mockFetchOnce({ status: 204 });
    const client = new ApiClient({ baseUrl: "http://api.test" });

    const result = await client.delete<void>("/api/v1/roles/r1");

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe("http://api.test/api/v1/roles/r1");
    expect(init.method).toBe("DELETE");
    expect(result).toBeUndefined();
  });

  it("strips a trailing slash from the base URL", async () => {
    const fetchMock = mockFetchOnce({ status: 200, body: {} });
    const client = new ApiClient({ baseUrl: "http://api.test/" });

    await client.get("/api/v1/things");

    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe("http://api.test/api/v1/things");
  });
});

describe("ApiClient cookie sessions", () => {
  function sequence(...statuses: number[]) {
    const fetchMock = vi.fn();
    for (const status of statuses) {
      fetchMock.mockResolvedValueOnce({
        status,
        ok: status >= 200 && status < 300,
        json: async () => (status >= 400 ? { code: "UNAUTHORIZED", message: "no", details: [] } : { ok: true }),
      } as Response);
    }
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  }

  it("cookie mode sends the opt-in header and includes credentials", async () => {
    const fetchMock = sequence(200);
    const client = new ApiClient({ baseUrl: "http://api.test", authMode: "cookie" });

    await client.get("/api/v1/users/me");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Headers).get("X-GuildDesk-Auth")).toBe("cookie");
    expect(init.credentials).toBe("include");
  });

  it("body mode (default) sends neither", async () => {
    const fetchMock = sequence(200);
    const client = new ApiClient({ baseUrl: "http://api.test" });

    await client.get("/api/v1/users/me");

    const [, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect((init.headers as Headers).has("X-GuildDesk-Auth")).toBe(false);
    expect(init.credentials).toBeUndefined();
  });

  it("refreshes once on a 401 and retries the request with the new token", async () => {
    const fetchMock = sequence(401, 200);
    let token = "expired";
    const onUnauthorized = vi.fn(async () => {
      token = "fresh";
      return true;
    });
    const client = new ApiClient({ baseUrl: "http://api.test", getAccessToken: () => token, onUnauthorized });

    await expect(client.get("/api/v1/users/me")).resolves.toEqual({ ok: true });

    expect(onUnauthorized).toHaveBeenCalledTimes(1);
    const retried = fetchMock.mock.calls[1] as [string, RequestInit];
    expect((retried[1].headers as Headers).get("Authorization")).toBe("Bearer fresh");
  });

  it("does not loop: a second 401 after the retry is returned as an error", async () => {
    sequence(401, 401);
    const onUnauthorized = vi.fn(async () => true);
    const client = new ApiClient({ baseUrl: "http://api.test", onUnauthorized });

    await expect(client.get("/api/v1/users/me")).rejects.toBeInstanceOf(ApiRequestError);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it("does not retry when the refresh failed, nor for authentication endpoints", async () => {
    sequence(401, 401);
    const onUnauthorized = vi.fn(async () => false);
    const client = new ApiClient({ baseUrl: "http://api.test", onUnauthorized });

    await expect(client.get("/api/v1/users/me")).rejects.toBeInstanceOf(ApiRequestError);
    await expect(client.post("/api/v1/auth/refresh", {}, { skipAuthRetry: true })).rejects.toBeInstanceOf(
      ApiRequestError,
    );
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });
});
