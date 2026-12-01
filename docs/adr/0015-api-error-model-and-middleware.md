# ADR 0015: API error model and middleware

- Status: Accepted
- Date: 2026-12-01

## Context

The same FastAPI application serves a JSON API (`/api/v1`), server-rendered
HTML pages and a WebSocket feed. Errors have to be consistent for API clients,
friendly in the browser, and must never leak internals. The PRD asks for RFC
9457 problem documents, strict security headers and upload limits.

## Decision

1. **One mapping from exceptions to problems** (`api/problems.py`,
   `problem_for(exc)`): domain errors map to `422` (validation, insufficient
   data), `401`, `403`, `404` and `409` (conflict, invalid transition, release
   blocked, four-eyes violation); request validation errors carry an `errors`
   list; unexpected exceptions become a generic `500` without details. Problem
   `type` values are `urn:pressline:problem:<slug>` (`about:blank` for plain
   HTTP errors). The rejected input is never echoed back.
2. **HTML rendering is a pluggable step.** The web package registers a renderer
   that turns the same problem into an error page, an inline HTMX fragment, or a
   redirect to `/login` for `401`. It applies only outside `/api/` and only to
   clients that ask for HTML; scripts and probes always get problem+json.
3. **Plain ASGI middleware** for request context (request id, structlog
   context, access log, last-resort `500` with security headers) and for
   security headers (`default-src 'self'`, `frame-ancestors 'none'`,
   `nosniff`, `Referrer-Policy`, `Cache-Control: no-store` outside `/static`).
   Plain ASGI keeps streaming responses and WebSockets untouched.
4. **Own body-size limit.** A middleware rejects request bodies above 2 MiB
   (multipart uploads: the configured 10 MB plus a small allowance for form
   overhead) with a problem document; the CSV endpoint additionally counts bytes
   while reading. FastAPI's built-in limit answers in plain text from outside
   the middleware stack, which would bypass points 1 and 3.
5. **WebSocket policy.** `/ws/live` requires a logged-in session and an `Origin`
   that matches the host or `PRESSLINE_PUBLIC_URL` (against cross-site WebSocket
   hijacking); violations close with `1008`. Every client has a bounded queue; a
   client that cannot keep up is disconnected with `1013` instead of slowing the
   broadcast. The server sends a heartbeat every 15 s.
6. **No CDN for API docs.** FastAPI's Swagger UI and ReDoc load scripts from a
   CDN, which the CSP forbids. `/docs` is instead a script-free HTML page
   rendered from `/api/v1/openapi.json`; `/redoc` is disabled.

## Consequences

- API clients can switch on the problem `type` instead of parsing messages.
- Handlers stay thin: they raise domain errors and never build error bodies.
- The `/docs` page has no "try it out"; clients use the OpenAPI JSON with their
  own tooling.

## Alternatives considered

- **Starlette `BaseHTTPMiddleware`**: simpler to write, but it buffers
  responses and does not wrap WebSockets.
- **Vendoring Swagger UI**: possible, but it needs inline scripts or a CSP
  exception for a page the UI does not need.
