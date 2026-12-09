import { describe, expect, it } from "vitest";
import { resolveApiBaseUrl } from "../apiClient";

describe("resolveApiBaseUrl", () => {
  it("uses the page's own origin in development, whatever VITE_API_BASE_URL says", () => {
    // Same-origin requests through the Vite proxy: no CORS preflight from localhost or 127.0.0.1.
    expect(resolveApiBaseUrl({ DEV: true, VITE_API_BASE_URL: "http://localhost:8000" })).toBe("");
  });

  it("uses VITE_API_BASE_URL in production builds, or the same origin when unset", () => {
    expect(resolveApiBaseUrl({ DEV: false, VITE_API_BASE_URL: "https://api.example.com" })).toBe("https://api.example.com");
    expect(resolveApiBaseUrl({ DEV: false })).toBe("");
  });
});
