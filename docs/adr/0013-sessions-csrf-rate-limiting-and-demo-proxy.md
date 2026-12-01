# ADR 0013: Sessions, CSRF, in-memory rate limiting and the demo fault proxy

- Status: Accepted
- Date: 2026-12-01

## Context

The web application is public (ADR 0007) and runs in demo mode: anonymous
visitors log in with published demo accounts, start batches and inject simulator
faults. The browser UI is server rendered (ADR 0006) and uses form posts and
HTMX requests. The simulator control API has no authentication of its own; it is
a test fixture.

## Decision

1. **Server-side authorisation, signed session cookie.** The browser
   authenticates with Starlette's `SessionMiddleware` (cookie signed with
   `itsdangerous` using `PRESSLINE_SECRET_KEY`), `HttpOnly`, `SameSite=Lax`,
   `Secure` in production, limited lifetime. Role checks happen in FastAPI
   dependencies, never in templates. Signing a batch decision requires
   re-entering username and password. Machine-to-machine ingest uses
   `X-API-Key` instead (argon2-hashed keys, ADR 0010).
2. **CSRF: synchroniser token.** A random token is stored in the session and
   must be echoed in a hidden form field or, for HTMX, a request header on every
   state-changing request. `SameSite=Lax` is defence in depth, not the
   mechanism.
3. **In-memory token-bucket rate limiting per client IP**: login 10/min, demo
   faults 6/min, CSV upload 3/min, signatures 10/min (configurable under
   `web.rate_limits`). Exceeding a limit returns `429` as problem+json. The
   client IP is the one uvicorn derives from `X-Forwarded-For`, which it trusts
   only from the Docker network gateway, the address under which the host-local
   `cloudflared` arrives (see `docker-compose.prod.yml`).
4. **Demo fault proxy.** The UI never talks to the simulator. In demo mode the
   web service exposes `/api/v1/demo/state` and `/api/v1/demo/faults` and
   forwards only an allowlisted set of fault types with bounded parameters to
   the control API; anything else is rejected with `400`. Ports 8100 and 4840
   are never published in production. The allowlist and its ranges live in one
   place (`api/demo.py`) and are deliberately narrower than what the simulator
   accepts:

   | Fault | Parameters (default, allowed range) |
   |---|---|
   | `punch_wear` | `station` 1..N, `rate_kn_per_rev` 0.2 (0.05 to 0.5) |
   | `fill_drift` | `rate_mg_per_rev` 1.0 (-2.0 to 2.0, not 0) |
   | `sticking` | `station` 1..N, `rate_n_per_rev` 10 (1 to 20) |
   | `noise_burst` | `duration_revs` 20 (1 to 100), `factor` 4 (1.5 to 5) |
   | `data_gap` | `revs` 5 (1 to 20) |

   `PUT /api/v1/demo/speed` (10 to 100 rpm) and the equivalent HTML form posts
   of the dashboard's demo panel go through the same validation.
5. **Client IP.** `request.client.host` as rewritten by uvicorn's
   `--proxy-headers`; `CF-Connecting-IP` is honoured on top of that only when the
   socket peer is a loopback address (`api/security.py`).

## Consequences

- **Single-instance limitation.** The rate limiter's buckets live in process
  memory: they reset on restart and are not shared between processes. The web
  service must therefore run as one uvicorn process; scaling out would require a
  shared store (PostgreSQL or Redis). For one demo host this is sufficient, and
  Cloudflare's edge protection sits in front of it.
- Rotating `PRESSLINE_SECRET_KEY` invalidates all sessions, which is the
  intended way to log everyone out.
- Visitors can disturb the simulated press only within the allowlist, and every
  disturbance disappears with the nightly reset.
- Admin functions (users, API keys) are not reachable with the demo accounts.
- **Login CSRF is accepted.** The login form is exempt from the CSRF check
  (there is no session yet). An attacker could log a victim into a demo
  account; with public demo credentials this gains nothing. Every login clears
  the previous session and issues a fresh CSRF token.
- **Logout cannot revoke a copied cookie.** The session lives entirely in the
  signed cookie, so a copy taken before logout stays valid until it expires
  (`web.session_max_age_seconds`, 8 hours). Server-side sessions would fix this
  at the cost of a session table; for a demo the trade-off is acceptable, and
  every request re-loads the user, so deactivating an account takes effect
  immediately.

## Alternatives considered

- **JWT in local storage**: exposed to XSS and needs its own revocation story;
  a server-rendered app has no need for it.
- **Double-submit cookie without server state**: works, but the session already
  exists, so storing the token there is simpler.
- **Rate limiting only at Cloudflare**: per-endpoint rules on the free plan are
  limited, and local development would have no limits to test against.
- **Exposing the control API behind authentication**: a second auth system for a
  test fixture; the allowlisting proxy keeps the fixture private.
