import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiClient, ApiRequestError, NETWORK_ERROR_CODE, UNEXPECTED_RESPONSE_CODE } from "../src/client";
import { createAuthApi } from "../src/auth";

function mockFetchOnce(body: unknown, status = 200) {
  const fetchMock = vi.fn().mockResolvedValue({
    status,
    ok: status >= 200 && status < 300,
    json: async () => body,
  } as Response);
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function lastCall(fetchMock: ReturnType<typeof vi.fn>) {
  const [url, init] = fetchMock.mock.calls.at(-1) as [string, RequestInit];
  return { url, method: init.method, body: init.body ? JSON.parse(init.body as string) : undefined, headers: init.headers as Headers };
}

const PROFILE = { id: "u1", org_id: "o1", email: "new@example.com", display_name: "A", status: "active", mfa_enabled: false, username: "anas" };

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("account management api", () => {
  const auth = () => createAuthApi(new ApiClient({ baseUrl: "http://api.test", getAccessToken: () => "tok" }));

  it("changes the username with PUT /users/me/username", async () => {
    const fetchMock = mockFetchOnce({ data: PROFILE });
    const result = await auth().changeUsername("anas");
    expect(result.username).toBe("anas");
    expect(lastCall(fetchMock)).toMatchObject({ url: "http://api.test/api/v1/users/me/username", method: "PUT", body: { username: "anas" } });
    expect(lastCall(fetchMock).headers.get("Authorization")).toBe("Bearer tok");
  });

  it("requests an email change with the current password", async () => {
    const fetchMock = mockFetchOnce(null, 202);
    await auth().requestEmailChange("new@example.com", "current-pw");
    expect(lastCall(fetchMock)).toMatchObject({
      url: "http://api.test/api/v1/users/me/email/change",
      method: "POST",
      body: { new_email: "new@example.com", current_password: "current-pw" },
    });
  });

  it("confirms an email change with the token", async () => {
    const fetchMock = mockFetchOnce({ data: PROFILE });
    const result = await auth().confirmEmailChange("token-value-1234567890");
    expect(result.email).toBe("new@example.com");
    expect(lastCall(fetchMock)).toMatchObject({
      url: "http://api.test/api/v1/users/me/email/change/confirm",
      method: "POST",
      body: { token: "token-value-1234567890" },
    });
  });

  it("changes the password with POST /users/me/password/change", async () => {
    const fetchMock = mockFetchOnce(undefined, 204);
    await auth().changePassword("old-pw", "new-pw");
    expect(lastCall(fetchMock)).toMatchObject({
      url: "http://api.test/api/v1/users/me/password/change",
      method: "POST",
      body: { current_password: "old-pw", new_password: "new-pw" },
    });
  });

  it("surfaces the server's message for a refused change", async () => {
    mockFetchOnce({ code: "CONFLICT", message: "This username is already taken in your organization", correlation_id: null, details: [] }, 409);
    const error = await auth().changeUsername("taken").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiRequestError);
    expect((error as ApiRequestError).status).toBe(409);
    expect((error as ApiRequestError).message).toBe("This username is already taken in your organization");
  });
});

describe("network failures", () => {
  it("turns a request the browser could not send (e.g. a refused CORS preflight) into a clear ApiRequestError", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("Failed to fetch")));
    const client = new ApiClient({ baseUrl: "http://api.test" });

    const error = await client.post("/api/v1/users/me/password/change", {}).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiRequestError);
    expect((error as ApiRequestError).status).toBe(0);
    expect((error as ApiRequestError).code).toBe(NETWORK_ERROR_CODE);
    expect((error as ApiRequestError).message).toContain("Couldn't reach the GuildDesk API");
  });

  it("reports a gateway's non-JSON answer (the dev proxy's 502 when the API is down) with its status", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(new Response("Bad Gateway", { status: 502, headers: { "Content-Type": "text/plain" } })),
    );
    const client = new ApiClient({ baseUrl: "" });

    const error = await client.post("/api/v1/auth/login", { org_slug: "a", email: "b@c.d", password: "p" }).catch((e: unknown) => e);

    expect(error).toBeInstanceOf(ApiRequestError);
    expect((error as ApiRequestError).status).toBe(502);
    expect((error as ApiRequestError).code).toBe(UNEXPECTED_RESPONSE_CODE);
    expect((error as ApiRequestError).message).toBe(
      "The GuildDesk API is not responding (HTTP 502). Check that the API is running and has finished starting, then try again.",
    );
  });

  it("still passes the API's own JSON errors through unchanged", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(JSON.stringify({ code: "VALIDATION_FAILED", message: "Email or password is incorrect", correlation_id: "c", details: [] }), {
          status: 422,
          headers: { "Content-Type": "application/json" },
        }),
      ),
    );
    const error = await new ApiClient({ baseUrl: "" }).post("/api/v1/auth/login", {}).catch((e: unknown) => e);
    expect((error as ApiRequestError).message).toBe("Email or password is incorrect");
  });
});
