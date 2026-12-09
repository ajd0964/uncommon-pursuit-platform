# 0059. The platform's own API, version 1: tokens, rights, limits, the record and coverage

Date: 2026-12-09
Status: accepted. The rulings below stand until the owner vetoes them.

## Context

The owner asked on 2026-12-09 for full API functionality, and set a standing rule the same day: build a feature ourselves whenever we can build it at the best quality and delivery, and use an outside provider only when we cannot. The API is therefore built in-house and serves the platform's own doors and apps first (the field app, the resident app, scripts, the AI tool loop). An outside client is a third-party integration and needs the Principal's authorization before activation (D16 v80 §11, read 2026-12-09); none is enabled by this decision.

Trace: register F01.14 (Open API; parity: PM INT01 offered by 13 of 14, hospitality F1101 by 14 of 18). D24 v15 §09 (no sharing with third parties without consent), §11 (system access ends on the last day), §12 (a resident may ask how their information was handled). Cohort read from public documentation on 2026-12-09: Apaleo (REST, OpenAPI, scopes that the user's role must also permit, 429 with Retry-After), Mews (POST operations, client and access tokens, sliding window), Entrata (RPC over POST, OAuth 2.0, partner agreement required), AppFolio (partner catalog), Yardi (interface partner program with an annual fee per interface).

## Decision

1. **Channels** (migration 0054). `identity.app_session.kind` is `browser` or `api`. `governance.actor_party()` resolves a session only on the channel named by `upp.channel` (unset is browser), so an API token opens nothing at the screens and a browser cookie opens nothing at the API. Every row-level security policy is unchanged.
2. **Tokens.** `api.token` names the holder, the rights the token is limited to (`scopes`, feature to VAED), its life (at most 90 days, enforced by a constraint) and its revocation. The secret begins `upp_`, is shown once and is kept only as a SHA-256 digest. Personal tokens are issued only at the console (`/team/admin/api`), by the signed-in holder for themselves, through `api.issue_token`, which checks Add on `admin.api` in the database. Apps sign in at `POST /api/v1/sessions` (password, roles, second factor) for an eight-hour app token carrying every right the person's roles grant.
3. **Rights.** A call carries the intersection of the holder's role grants at that moment and the token's scopes. Each operation declares its feature and right once (`upp.api.door.op`); the door checks it and the OpenAPI document shows it. A role ending ends the token's reach on the next call.
4. **Limits.** 600 calls a minute per token by default (1 to 3,000 per token), counted in Postgres so every worker shares one count. A refused call returns 429 with `Retry-After` and is not counted. Sign-in is limited to 10 attempts a minute per sign-in name and 60 per address.
5. **The record.** `api.request_log` keeps one append-only row per call: request id, token, person, route, feature and right needed, status, outcome, time taken, address and user agent. No request or response body is kept.
6. **Writes** accept `Idempotency-Key`. The key's outcome commits with the write; a retry returns the first outcome with `Idempotent-Replayed: true`; the same key with a different body is refused.
7. **Shape.** `/api/v1`, JSON, resource paths, RFC 9457 problems with stable `urn:upp:problem:*` types, keyset pagination (newest first, `limit` up to 200, opaque `cursor`), money as decimal strings, times in ISO 8601. OpenAPI 3.1 at `/api/v1/openapi.json` for any valid token. Version 1 changes only by addition.
8. **One rule, every door.** Where a screen handler held a business rule, the API pull request moves it into the domain package and both call it. This PR moves resolving a service request (preventive work closes only through its checklist) into `upp.service.actions.resolve_request`.
9. **Coverage.** `upp.api.coverage.PLAN` names the pull request that will serve each live or partial feature not yet served. `test_every_feature_is_covered_or_planned` fails when a built feature has neither an operation nor a plan entry, or stays listed after it is served. A feature not yet built gets its API in the pull request that builds it.

This PR serves: `/me`, `/features`, `/sessions`, `/tokens` (admin.api), `/properties` (portfolio.properties), `/households` (residents.households) and `/service-requests` with respond and resolve (service.requests).

## Rulings held for the owner's veto

- Personal tokens are issued only at the console, never through the API, so no token mints another.
- Seeded grants of API Access (`admin.api`, View, Add, Delete): the Principal and the Administrator. Other roles get it in the role editor.
- Token life: 7, 30 or 90 days at the console; 90 is the ceiling in the database. App sign-ins last eight hours, the browser session's length.
- 600 calls a minute per token. Apaleo allows 3,500 a minute per live account; ours is per token and can be raised per token to 3,000.
- No webhooks and no partner marketplace in version 1. Outside clients wait for a Principal authorization under D16 §11 and its own D16 §03 evaluation.
- The OpenAPI document is served to authenticated callers only, not published.
