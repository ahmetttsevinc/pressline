# ADR 0007: Single-host deployment behind Cloudflare Tunnel

- Status: Accepted
- Date: 2026-12-01

## Context

PressLine must be reachable at `https://pressline.asevinc.com` so that
visitors can try it without installing anything. The owner runs a Proxmox
home lab; the home connection has no reliable public IPv4 address, and opening
router ports to a home network is undesirable.

The runtime is not request/response shaped:

- the simulator is a long-running OPC UA server that produces a revolution every
  0.6 to 6 seconds,
- the ingest worker holds a permanent OPC UA subscription,
- the web service holds a permanent `LISTEN` connection (ADR 0002) and
  long-lived WebSockets,
- PostgreSQL with TimescaleDB keeps state between requests.

## Decision

Run the whole stack with Docker Compose (`docker-compose.prod.yml`) on one Debian
12 VM (2 vCPU, 4 GB RAM, 30 GB disk). Ingress is exclusively a Cloudflare Tunnel:

- `cloudflared` runs as a **systemd service on the VM, outside Compose**, so the
  tunnel (and the SSH route used for deployments, ADR 0008) survives a broken or
  restarting stack.
- The tunnel is remotely managed (token based); public hostnames are configured
  in the Cloudflare dashboard. `deploy/cloudflared/config.example.yml` documents
  the equivalent ingress rules.
- The VM has no inbound port open to the internet and the router forwards
  nothing. Only `web` publishes a port, and only on `127.0.0.1:8000`. The OPC UA
  port 4840 and the simulator control port 8100 exist only on the compose network.
- TLS terminates at Cloudflare; WebSockets pass through the tunnel without
  configuration. The server sends a heartbeat every 15 s and `live.js`
  reconnects, because Cloudflare may close idle connections.

## Consequences

- No public IP, no port forwarding, no certificate management on the host;
  Cloudflare's edge absorbs scanning and simple floods.
- The application sees the visitor address only through proxy headers, so the
  web service trusts `X-Forwarded-For` from the Docker network gateway and
  nothing else (see the comment in `docker-compose.prod.yml` and ADR 0013).
- Single point of failure: if the VM, the Proxmox host or the home connection is
  down, the demo is down. There are no backups by design (non-goal); the demo
  data is reset every night.
- Costs are zero beyond the domain and electricity.

**Why not serverless.** Scale-to-zero platforms (Cloud Run, Lambda, Vercel)
terminate idle instances and bill per request. The OPC UA server, the ingest
subscription and the `LISTEN` connection must run continuously, and the
simulator would stop producing data between visits. Keeping instances warm
removes the cost advantage and still leaves a managed PostgreSQL with
TimescaleDB to pay for.

## Alternatives considered

- **Rented VPS with a public IP and a reverse proxy (Caddy)**: straightforward,
  but costs money and exposes ports 80/443 and SSH to the internet.
- **PaaS (Fly.io, Render, Railway)**: workable for long-running containers, but
  TimescaleDB is not available as a managed add-on everywhere and the free tiers
  sleep.
- **Kubernetes (k3s)**: explicitly a non-goal; it adds operational surface
  without benefit for six containers on one host.
- **cloudflared inside Compose**: simpler file layout, but a failed `compose up`
  would take down the very route needed to repair it.
