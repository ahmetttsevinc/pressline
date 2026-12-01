# ADR 0008: CD over SSH through Cloudflare Access with a service token

- Status: Accepted
- Date: 2026-12-01

## Context

Every push to `main` that passes CI should reach production automatically. The
host has no inbound ports (ADR 0007), so a GitHub-hosted runner cannot simply
SSH to it. The repository is public.

The obvious workaround, a self-hosted GitHub Actions runner on the VM, is unsafe
on a public repository: workflows triggered by pull requests from forks can run
arbitrary code on self-hosted runners, and GitHub explicitly advises against
that combination. The runner would also need broad rights on the host.

## Decision

Deploy from GitHub-hosted runners over SSH, tunnelled through Cloudflare Access:

- A Cloudflare Access application protects `ssh-pressline.asevinc.com`, which the
  tunnel routes to `ssh://localhost:22` on the VM. Its only automated policy is
  "Service Auth" with one service token.
- The `deploy` job installs `cloudflared` and uses it as SSH `ProxyCommand`
  (`cloudflared access ssh --hostname %h --service-token-id ... --service-token-secret ...`).
  The host key is pinned through a `known_hosts` entry stored as a secret
  (`StrictHostKeyChecking yes`, never `accept-new`).
- The job copies `docker-compose.prod.yml` and `deploy/remote_deploy.sh` to
  `/opt/pressline/` and runs `remote_deploy.sh sha-<7 char sha>`. The script
  pulls the image, runs `docker compose up -d --remove-orphans`, waits up to
  120 s for `/readyz` and rolls back to the previous tag if the new one does not
  become ready. A later failing production smoke suite triggers
  `remote_deploy.sh --rollback`.
- Secrets live only in the GitHub `production` environment
  (`CF_ACCESS_CLIENT_ID`, `CF_ACCESS_CLIENT_SECRET`, `DEPLOY_SSH_HOST`,
  `DEPLOY_SSH_USER`, `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS`). Application
  secrets stay in `/opt/pressline/.env` on the host and never pass through
  GitHub.
- The image is public on GHCR, so the host pulls without registry credentials.
- Deploy jobs share the concurrency group `deploy-prod` with
  `cancel-in-progress: false`: a running deployment is never cancelled.

### Rule: expand/contract migrations

Because a rollback starts the **previous** image against the **current**
database, every schema migration must be backward compatible for one release:

1. **Expand**: a release only adds (nullable or defaulted columns, new tables,
   new indexes). The previous release keeps working on the expanded schema.
2. **Migrate code**: a later release starts using the new structure.
3. **Contract**: only when no deployable release depends on the old structure
   any more does a further release drop or rename it.

Renames are an add, a copy and a later drop; never a single `ALTER ... RENAME`.

## Consequences

- No inbound port, no self-hosted runner, no code from forks near the host.
  Deploy jobs run only for pushes to `main` and can additionally be gated by
  environment protection rules (required reviewers, branch restriction).
- Access to production can be revoked in one place (the service token) without
  touching the VM.
- The `deploy` user is in the `docker` group, which is root-equivalent on the
  VM. A leaked deploy key plus service token means host compromise. Mitigations:
  both are stored only as environment secrets, the token can be rotated in the
  Cloudflare dashboard, and the key can later be restricted to a forced command
  that only accepts the deploy script.
- Alembic refuses to upgrade from a revision it does not know. The `migrate`
  service therefore runs `python -m pressline.migrate`, which skips the upgrade
  (with a warning) when the database is at a revision unknown to the image, and
  `/readyz` accepts that state (`persistence/migrations.py`, `MigrationStatus`).
  The previous image can thus start against a newer schema; the expand/contract
  rule is what makes running on it safe. The runbook (`docs/deployment.md`)
  describes the manual way out when a migration broke the rule.
- The pipeline depends on Cloudflare Access being available; if it is not,
  deployment waits, the running system is unaffected.

## Alternatives considered

- **Self-hosted runner on the VM**: rejected for public repositories (see
  Context).
- **Pull-based deployment** (a timer or Watchtower on the host polling GHCR):
  no inbound path at all, but no synchronous feedback in the workflow, no
  coordinated smoke test and rollback, and a second deployment mechanism to
  maintain.
- **A VPN mesh (Tailscale/WireGuard) for the runner**: works well, but adds a
  second overlay network next to the Cloudflare Tunnel that already exists.
- **Ansible**: more structure than one idempotent shell script needs for one
  host and one Compose file.
