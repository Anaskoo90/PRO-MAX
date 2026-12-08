# OAuth login: flow binding (breaking change) and PKCE

Applies from PR #3 (`fix/p0-concurrency-and-proxy`). Endpoints:
`GET /api/v1/auth/oauth2/{provider}/authorize` and `POST /api/v1/auth/oauth2/{provider}/callback`.

## Why it changed

Before, the `state` returned by `/authorize` was enough to finish a login. Anyone who
obtained a state (from a URL, a log, a link sent to a victim) could complete a login in
another browser: the classic OAuth *login CSRF*, which signs the victim into an account the
attacker controls. Now every flow carries a random **binding** nonce that only the client
that started it holds. The state contains only a SHA-256 hash of it, and the callback
refuses a state presented without its own binding.

## Who must change

Any client of the two OAuth endpoints. In this repository none does (the web app, the admin
app, the api-client package and the Discord bot have no OAuth code). Third-party, mobile or
future clients must follow this guide.

## Authorize: `GET /api/v1/auth/oauth2/{provider}/authorize?org_id=<uuid>`

| | Before | After: API clients | After: browsers (cookie mode) |
|---|---|---|---|
| Request headers | none | none | `X-GuildDesk-Auth: cookie`; send credentials (`fetch(..., {credentials: "include"})`) |
| Response `data` | `authorization_url`, `state` | `authorization_url`, `state`, **`binding`** (string) | `authorization_url`, `state`, `binding: null` |
| Cookie set | none | none | `__Secure-gd_oauth`: HttpOnly, Secure, SameSite=Lax, path `/api/v1/auth/oauth2`, Max-Age 600 |

## Callback: `POST /api/v1/auth/oauth2/{provider}/callback`

| | Before | After: API clients | After: browsers (cookie mode) |
|---|---|---|---|
| Body | `{"code", "state"}` | `{"code", "state", "binding"}`; `binding` **required**, at most 128 characters | `{"code", "state"}`; a `binding` in the body is **ignored** |
| Headers | none | none | `X-GuildDesk-Auth: cookie`, an allowed `Origin`, credentials included |
| Success | 200, tokens (or MFA challenge) | unchanged | unchanged; the binding cookie is cleared |

### Errors

| Situation | Response |
|---|---|
| `binding` missing, empty or wrong; cookie missing (cookie mode); state expired, reused, malformed or for another provider | **422** `VALIDATION_FAILED`, message `oauth_state token is invalid` (the same response as before for a bad state; the cause is deliberately not distinguished) |
| Cookie mode from a non-allowed `Origin`, or `Sec-Fetch-Site: cross-site` | **403** |
| Callback body `binding` longer than 128 characters | **422** (request validation) |
| Provider refused the code | **503** (unchanged) |

## Client migration checklist

1. **Store `binding` with `state`**, on the device that called `/authorize`, for the
   duration of the flow only (for example, in memory or in secure app storage). Delete both
   when the flow ends.
2. **Never send `binding` anywhere but the callback.** Do not put it in the authorization
   URL, the redirect URI, a deep link, analytics or logs. The provider never needs it.
3. **API clients:** send `binding` in the callback body. **Browsers:** send nothing; the
   HttpOnly cookie travels by itself. Use the `X-GuildDesk-Auth: cookie` header on both
   requests and include credentials.
4. **Finish within 10 minutes.** A state is single-use. After any 422, start a new flow from
   `/authorize`; do not retry the callback with the same state.
5. A refused callback (for example, from another browser) does **not** consume the state, so
   the client that holds the binding can still finish.
6. **Browser deployments:** the provider's redirect must land on a page of the web app (same
   site as the API), which then posts the callback. The cookie is SameSite=Lax, path-scoped
   to the OAuth endpoints and unreadable by script.

## Deploy effects

- Flows started before the deploy fail once with 422 and must be restarted.
- No database change. The OpenAPI schema gains `binding` on the authorize response and the
  callback request.
- No versioned endpoint: the old contract is not kept, because keeping it would keep the
  vulnerability.

## Limitation

The web app has no OAuth sign-in yet. The browser (cookie) variant is tested at the API
level only; no end-to-end browser flow exists or has been verified.

## PKCE (RFC 7636, S256): implemented, disabled

PKCE ties the authorization **code** to the flow that requested it, so an intercepted code
cannot be redeemed by anyone else. It complements the binding, which ties the **state** to
the client.

- **How it works here:** the server derives the `code_verifier` from the state's id with an
  HMAC under the signing key (43 characters, recomputed at the callback, never stored and
  never sent to clients). The authorization URL carries `code_challenge` (S256), and the
  token exchange sends `code_verifier` **in addition to** the client secret.
- **Switch:** per provider, `OAUTH_DISCORD_PKCE=off|s256`, default **`off`**. Clients are
  unaffected either way.
- **Why it is off:** Discord's documentation names S256 PKCE for the authorization-code
  exchange, but does not document whether a confidential client may send its secret and a
  verifier together, nor that a wrong verifier is refused. PKCE that the provider does not
  enforce adds nothing.

### Before enabling it for a provider

Run the manual check against a **staging** OAuth application of that provider, from a
machine that can reach it:

```
cd services/platform
OAUTH_DISCORD_CLIENT_ID=... OAUTH_DISCORD_CLIENT_SECRET=... OAUTH_DISCORD_REDIRECT_URI=... \
  python -m app.identity.verify_oauth_pkce discord
```

It runs three real authorizations, signing in with a test account each time:

1. wrong `code_verifier`, which must be refused;
2. no `code_verifier`, which must be refused;
3. the correct `code_verifier`, which must succeed.

It prints only statuses and OAuth error codes, never a token, code, verifier or secret.

Enable `s256` only if it ends with `PASS`. Record the date and result in
`docs/operations/security-hardening-rollout.md`. Re-run it if the provider announces OAuth
changes.
