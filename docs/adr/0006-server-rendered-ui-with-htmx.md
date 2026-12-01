# ADR 0006: Server-rendered UI with HTMX instead of a SPA

- Status: Accepted
- Date: 2026-12-01

## Context

The UI has a handful of pages (dashboard, batches, batch detail, products, audit
trail, admin) with forms, a few charts and one live feed. It is built and
maintained by backend developers. Security requirements include a strict
Content Security Policy, CSRF protection and role checks that cannot be
bypassed by a client. No CDN may be used at runtime.

## Decision

Render HTML on the server with Jinja2 and use HTMX for partial updates (modals,
filtered tables, form submissions). Chart.js draws the charts. Both libraries are
vendored with pinned versions under `src/pressline/web/static/vendor/`. A small,
framework-free `live.js` maintains the WebSocket connection (with reconnect and
backoff) and updates the dashboard. The only inline script content is
configuration JSON; all behaviour lives in static files, so the CSP can stay at
`default-src 'self'`.

## Consequences

- One language and one deployment unit; templates call the same services as the
  REST API, and authorisation is decided on the server.
- No JavaScript build step, no `node_modules`, no bundle to audit.
- Every interactive element carries a stable `data-testid`, which keeps the
  Playwright suite independent of styling.
- Rich client-side interactions (offline use, complex drag and drop) would be
  harder than in a SPA; none are required.
- Live charts still need JavaScript, deliberately limited to `live.js`.

## Alternatives considered

- **React or Vue SPA plus JSON API**: a second codebase, a build pipeline and
  client-side state for an application that is mostly forms and tables.
- **Streamlit / Dash**: quick dashboards, but weak control over authentication,
  CSRF, CSP and URL structure.
- **Plain server-rendered pages without HTMX**: full page reloads for every
  acknowledgement or filter change would make the dashboard feel sluggish.
