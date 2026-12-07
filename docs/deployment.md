# Deployment runbook

PressLine's live demo runs at **https://pressline.asevinc.com** on a single
Debian 13 VM in a Proxmox home lab, reachable only through a Cloudflare Tunnel.
This runbook covers the one-time setup, everyday operation and troubleshooting.
The design is explained in
[ADR 0007](adr/0007-single-host-deployment-behind-cloudflare-tunnel.md) and
[ADR 0008](adr/0008-cd-over-ssh-through-cloudflare-access.md).

Placeholders: `<owner>` is the GitHub user or organisation owning the
repository (lowercase for GHCR), `<lan-ip>` the VM's static address in the home
network, `<gateway>` the router's address.

## 1. Overview

```mermaid
flowchart LR
    browser["Visitor browser"] -- "HTTPS / WSS" --> edge["Cloudflare edge"]
    runner["GitHub Actions runner"] -- "SSH via Cloudflare Access<br/>service token" --> edge
    edge -- "tunnel (outbound from VM)" --> cfd
    subgraph vm["Debian 13 VM, no inbound internet ports"]
        cfd["cloudflared<br/>systemd service"]
        sshd["sshd :22"]
        subgraph stack["docker compose: docker-compose.prod.yml"]
            web["web<br/>127.0.0.1:8000"]
            others["db, migrate, simulator,<br/>ingest, reset"]
        end
    end
    cfd -- "pressline.asevinc.com" --> web
    cfd -- "ssh-pressline.asevinc.com" --> sshd
```

| Item | Value |
|---|---|
| Public URL | `https://pressline.asevinc.com` (public, no Access policy) |
| SSH hostname | `ssh-pressline.asevinc.com` (Cloudflare Access, service token) |
| VM | Debian 13 (cloud image), 2 vCPU, 4 GB RAM, 32 GB disk |
| Deploy directory | `/opt/pressline`, owned by user `deploy` |
| Files on the host | `.env` (secrets, never committed), `docker-compose.prod.yml` and `remote_deploy.sh` (copied by CI), `.current_tag`, `.previous_tag`, `.deploy.lock` |
| Image | `ghcr.io/<owner>/pressline:sha-<7 char sha>` (public package) |
| Published ports | only `127.0.0.1:8000` (web); 4840 and 8100 stay on the compose network |

`cloudflared` runs as a systemd service **outside** Compose, so the SSH route
keeps working while the stack is restarted or broken.

## 2. Prepare the VM

### 2.1 Create the VM

All server-side work happens on the Proxmox host and in the VM; no key or
secret is created on a workstation. Admin access to the VM goes from the
Proxmox host over the LAN.

On the Proxmox host (as root), create a key for admin access and a VM from the
Debian 13 generic cloud image with cloud-init. Pick a static address outside the
router's DHCP range:

```bash
[ -f /root/.ssh/id_ed25519 ] || ssh-keygen -t ed25519 -N "" -C "pve-admin" -f /root/.ssh/id_ed25519
cd /var/lib/vz/template
wget https://cloud.debian.org/images/cloud/trixie/latest/debian-13-genericcloud-amd64.qcow2

qm create 110 --name pressline --cores 2 --memory 4096 --cpu host \
  --net0 virtio,bridge=vmbr0 --scsihw virtio-scsi-single --ostype l26 \
  --agent enabled=1 --onboot 1
qm set 110 --scsi0 local-lvm:0,import-from=/var/lib/vz/template/debian-13-genericcloud-amd64.qcow2,discard=on,ssd=1
qm disk resize 110 scsi0 32G
qm set 110 --ide2 local-lvm:cloudinit --boot order=scsi0 --serial0 socket --vga serial0
qm set 110 --ciuser admin --sshkeys /root/.ssh/id_ed25519.pub \
  --ipconfig0 ip=<lan-ip>/24,gw=<gateway> --nameserver <gateway> --ciupgrade 1
qm cloudinit dump 110 network     # check address and gateway before the first boot
qm start 110
```

`qm set --sshkeys` fails if the key file does not exist, and then none of the
cloud-init options in that command are applied; check with `qm cloudinit dump`.
After about a minute: `ssh admin@<lan-ip>` from the Proxmox host. The cloud
user has passwordless `sudo`. No port forwarding is needed or wanted.

### 2.2 Base packages and automatic security updates

```bash
sudo apt-get update && sudo DEBIAN_FRONTEND=noninteractive apt-get -y full-upgrade
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y ca-certificates curl qemu-guest-agent unattended-upgrades
sudo systemctl enable --now qemu-guest-agent
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' \
  | sudo tee /etc/apt/apt.conf.d/20auto-upgrades > /dev/null
systemctl is-active qemu-guest-agent unattended-upgrades
```

`curl` is required by `remote_deploy.sh`; `flock` comes with `util-linux`.

### 2.3 Docker Engine and the Compose plugin (Docker's apt repository)

```bash
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list > /dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo docker run --rm hello-world
docker compose version
```

### 2.4 Deploy user and deploy directory

```bash
sudo adduser --disabled-password --gecos "PressLine deploy" deploy
sudo usermod -aG docker deploy
sudo install -d -o deploy -g deploy -m 0750 /opt/pressline
```

Membership in the `docker` group is equivalent to root on this VM. That is
accepted for a single-purpose demo host; see the consequences in ADR 0008.

### 2.5 SSH: deploy key and key-only login

Create the CI deploy key **on the VM**, for the `deploy` user (no passphrase,
it is used by CI). The public half goes into `authorized_keys`; the private
half becomes the GitHub secret `DEPLOY_SSH_KEY` (section 6.1) and is then
deleted from the VM:

```bash
sudo install -d -o deploy -g deploy -m 0700 /home/deploy/.ssh
sudo -u deploy ssh-keygen -t ed25519 -N "" -C "pressline-github-deploy" -f /home/deploy/.ssh/pressline_deploy -q
sudo -u deploy sh -c 'cat /home/deploy/.ssh/pressline_deploy.pub >> /home/deploy/.ssh/authorized_keys; chmod 600 /home/deploy/.ssh/authorized_keys'
sudo cat /home/deploy/.ssh/pressline_deploy      # copy into DEPLOY_SSH_KEY, BEGIN/END lines included
sudo rm /home/deploy/.ssh/pressline_deploy       # after the secret is saved
```

Disable password and root login (the cloud image already uses keys only; this
makes it explicit):

```bash
sudo tee /etc/ssh/sshd_config.d/10-pressline.conf > /dev/null <<'EOF'
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
EOF
sudo sshd -t && sudo systemctl reload ssh
```

Keep an existing session open while testing a new login in a second terminal.

### 2.6 Optional: host firewall

Nothing is exposed to the internet anyway (no port forwarding, `web` binds to
loopback). If you want a host firewall for the LAN side as well:

```bash
sudo apt-get install -y ufw
sudo ufw default deny incoming
sudo ufw default allow outgoing
sudo ufw allow from 192.168.0.0/16 to any port 22 proto tcp   # adjust to your LAN
sudo ufw enable
```

`cloudflared` connects outbound and reaches `127.0.0.1:8000` and `127.0.0.1:22`
over the loopback interface, which ufw allows.

## 3. Cloudflare Tunnel

1. Cloudflare dashboard, **Zero Trust**, **Networks**, **Tunnels**,
   **Create a tunnel**, type **Cloudflared**, name it `pressline`.
2. Choose **Debian**, 64-bit. The dashboard shows the commands to add
   Cloudflare's package repository, install `cloudflared` and register the
   connector. Run them on the VM; the last one has the form:

   ```bash
   sudo cloudflared service install <TUNNEL_TOKEN>
   ```

3. Check the connector:

   ```bash
   systemctl status cloudflared --no-pager
   journalctl -u cloudflared --since "10 min ago" --no-pager
   ```

   The tunnel shows as **Healthy** in the dashboard.

Menu names in the Cloudflare dashboard change from time to time; the concepts
(tunnel, public hostname, Access application, service token) stay the same.

### 3.1 Public hostnames

On the tunnel, tab **Public Hostname** (called "Published application routes"
in newer dashboards), add:

| Subdomain | Domain | Service |
|---|---|---|
| `pressline` | `asevinc.com` | `HTTP`, `127.0.0.1:8000` |
| `ssh-pressline` | `asevinc.com` | `SSH`, `localhost:22` |

`localhost:8000` works as well; `127.0.0.1` avoids an IPv6 attempt because
`web` is published on IPv4 loopback only. Cloudflare creates the DNS records.
`deploy/cloudflared/config.example.yml` documents the same rules in file form
(reference only; the tunnel is remotely managed).

WebSockets (`/ws/live`) need no extra settings.

## 4. Cloudflare Access for SSH

The SSH hostname must only be usable by the pipeline (and, optionally, by you).

1. **Service token**: Zero Trust, **Access**, **Service Auth**,
   **Create service token**, name `github-actions-pressline`, choose a duration
   (for example 1 year, note the expiry date). Copy the **Client ID** and
   **Client Secret** now; the secret is shown only once. They become the GitHub
   secrets `CF_ACCESS_CLIENT_ID` and `CF_ACCESS_CLIENT_SECRET`.
2. **Application**: Zero Trust, **Access**, **Applications**, **Add an
   application**, **Self-hosted**:
   - Application domain: `ssh-pressline.asevinc.com`
   - Policy: name `github-actions`, action **Service Auth**, include
     **Service Token** `github-actions-pressline`.
3. Do **not** create an Access application for `pressline.asevinc.com`. The
   demo must stay public for visitors.

Check from anywhere: `curl -sI https://ssh-pressline.asevinc.com` returns `302`
(redirect to the Access login) instead of `200`. Manual administration does not
go through this hostname; use the LAN path from the Proxmox host
(`ssh admin@<lan-ip>`).

The service token's secret is shown only once. If it is lost, delete the token,
create a new one and select the new token in the application's policy.

## 5. Pinned host key (`DEPLOY_KNOWN_HOSTS`)

CI verifies the VM's host key strictly (no `accept-new`). Read the key **on the
VM** and prefix it with the SSH hostname CI connects to:

```bash
awk '{print "ssh-pressline.asevinc.com", $1, $2}' /etc/ssh/ssh_host_ed25519_key.pub
```

The output is one line, for example
`ssh-pressline.asevinc.com ssh-ed25519 AAAAC3Nza...`. That line is the secret
`DEPLOY_KNOWN_HOSTS`. The hostname must equal `DEPLOY_SSH_HOST` exactly.

If the file is missing, read the key from the running daemon instead:

```bash
ssh-keyscan -t ed25519 127.0.0.1 2>/dev/null | sed 's/^127\.0\.0\.1/ssh-pressline.asevinc.com/'
```

Reinstalling the VM or regenerating host keys requires updating the secret.

## 6. GitHub

### 6.1 Environment and secrets

Repository **Settings**, **Environments**, **New environment** `production`:

- **Deployment branches and tags**: selected branches, `main` only.
- **Required reviewers** (optional): if enabled, both the `deploy` and the
  `smoke-prod` job wait for approval, because both use the environment
  (`smoke-prod` needs the SSH secrets for an automatic rollback).
- **Environment secrets**:

| Secret | Value |
|---|---|
| `CF_ACCESS_CLIENT_ID` | Client ID of the service token (section 4) |
| `CF_ACCESS_CLIENT_SECRET` | Client secret of the service token |
| `DEPLOY_SSH_HOST` | `ssh-pressline.asevinc.com` |
| `DEPLOY_SSH_USER` | `deploy` |
| `DEPLOY_SSH_KEY` | the private deploy key from section 2.5, including the BEGIN/END lines |
| `DEPLOY_KNOWN_HOSTS` | the line from section 5 |

With the GitHub CLI:

```bash
gh api -X PUT "repos/<owner>/pressline/environments/production"
gh secret set CF_ACCESS_CLIENT_ID     --env production
gh secret set CF_ACCESS_CLIENT_SECRET --env production
gh secret set DEPLOY_SSH_HOST         --env production --body ssh-pressline.asevinc.com
gh secret set DEPLOY_SSH_USER         --env production --body deploy
gh secret set DEPLOY_SSH_KEY          --env production   # paste the key from section 2.5
gh secret set DEPLOY_KNOWN_HOSTS      --env production --body "ssh-pressline.asevinc.com ssh-ed25519 AAAA..."
```

No application secret (database password, session key, admin password) is
stored in GitHub. They exist only in `/opt/pressline/.env`.

Under **Settings**, **Actions**, **General**, keep "Workflow permissions" at
read-only; the workflow requests `packages: write` for the `publish` job itself.

### 6.2 Image visibility on GHCR

The `publish` job pushes `ghcr.io/<owner>/pressline` with the tags
`sha-<7 char sha>` and `latest`. New packages are private, but the host pulls
without credentials, so the package must be public:

GitHub profile (or organisation), **Packages**, `pressline`, **Package
settings**, **Danger Zone**, **Change visibility**, **Public**.

This is possible only after the first push. Consequently the **very first**
pipeline run fails in `deploy` with a pull error (`denied` or `unauthorized`).
Make the package public, then use **Re-run failed jobs** on that workflow run.

## 7. Host configuration (`/opt/pressline/.env`)

Create the file on the VM; the secrets are generated there and never leave it
(`.env.prod.example` in the repository documents the same variables):

```bash
GH_OWNER=<owner>
sudo -u deploy tee /opt/pressline/.env > /dev/null <<EOF
PRESSLINE_IMAGE_OWNER=${GH_OWNER}
PRESSLINE_IMAGE_TAG=latest
POSTGRES_PASSWORD=$(openssl rand -hex 32)
PRESSLINE_SECRET_KEY=$(openssl rand -hex 32)
PRESSLINE_ADMIN_PASSWORD=$(openssl rand -base64 18 | tr -d '/+=')
PRESSLINE_ENV=prod
PRESSLINE_DEMO_MODE=true
PRESSLINE_PUBLIC_URL=https://pressline.asevinc.com
PRESSLINE_GIT_REPO_URL=https://github.com/${GH_OWNER}/pressline
PRESSLINE_LOG_LEVEL=INFO
TZ=Europe/Berlin
EOF
sudo chmod 600 /opt/pressline/.env
sudo grep ADMIN /opt/pressline/.env    # the admin password, when you need it
```

| Variable | Notes |
|---|---|
| `PRESSLINE_IMAGE_OWNER` | lowercase GitHub owner |
| `PRESSLINE_IMAGE_TAG` | managed by `remote_deploy.sh`; leave the placeholder |
| `POSTGRES_PASSWORD` | `openssl rand -hex 32`; part of a URL, so keep it hex. Only applied when the database volume is first created |
| `PRESSLINE_SECRET_KEY` | `openssl rand -hex 32`; signs sessions, at least 32 characters. Passed to `web` only |
| `PRESSLINE_ADMIN_PASSWORD` | strong password for `admin` (never shown in the UI). Passed to `migrate` and `reset` only, which run the seed |
| `PRESSLINE_ENV` | `prod` |
| `PRESSLINE_DEMO_MODE` | `true` (demo accounts, fault injection panel, rate limits) |
| `PRESSLINE_PUBLIC_URL` | `https://pressline.asevinc.com` |
| `PRESSLINE_GIT_REPO_URL` | `https://github.com/<owner>/pressline` (footer commit link) |
| `PRESSLINE_LOG_LEVEL` | `INFO` |
| `TZ` | `Europe/Berlin` (tooling only; PressLine computes in UTC) |

Write values without quotes. The compose file refuses to start if a required
variable is missing.

## 8. First deploy

1. Push to `main` (or merge a pull request).
2. Watch **Actions**, workflow **CI**: the test jobs, then `publish`, `deploy`,
   `smoke-prod`. On the very first run, handle the GHCR visibility as described
   in 6.2.
3. Open https://pressline.asevinc.com, log in as `operator / operator123!` and
   check that the dashboard updates. `https://pressline.asevinc.com/version`
   shows the deployed commit.

What `deploy` does: install `cloudflared` on the runner, write the SSH key and
pinned `known_hosts`, copy `docker-compose.prod.yml` and `remote_deploy.sh` to
`/opt/pressline/`, then run `remote_deploy.sh sha-<sha>` on the VM. The script
(serialised by `flock`):

1. reads `.current_tag`;
2. writes the new tag into `PRESSLINE_IMAGE_TAG` in `.env`;
3. `docker compose pull`, `docker compose up -d --remove-orphans` (`migrate`
   runs first; the other services wait for it);
4. polls `http://127.0.0.1:8000/readyz` for up to 120 s;
5. on success records `.previous_tag` / `.current_tag` and removes PressLine
   images other than those two;
6. on failure prints the last 200 log lines of every service, switches back to
   the previous tag (with the same health wait) and exits non-zero. On a first
   deploy there is nothing to go back to; the stack is left as is for
   inspection.

`smoke-prod` waits until `/version` reports the new commit, then runs
`tests/smoke` against production. If that fails after a healthy deploy, it calls
`remote_deploy.sh --rollback`.

## 9. Operating the stack

All commands on the VM as `deploy`:

```bash
cd /opt/pressline
alias dc='docker compose -f docker-compose.prod.yml --env-file .env'
dc ps                                  # state and health of every service
dc logs -f --tail 100 web ingest       # follow logs (JSON lines)
cat .current_tag .previous_tag         # what runs, what a rollback would start
curl -s http://127.0.0.1:8000/readyz   # readiness as the deploy script sees it
curl -s http://127.0.0.1:8000/version
docker stats --no-stream               # memory against the limits (db 1 GB, others 512 MB)
```

The compose file sets the project name `pressline`, so containers, the network
(`pressline_default`) and the database volume (`pressline_pgdata`) have stable
names. Logs rotate at 10 MB x 3 files per container.

### 9.1 Rollback

- **Automatic**: a deploy that does not become ready within 120 s rolls back by
  itself; a failing production smoke suite triggers `--rollback` from CI.
- **Manual**, to the tag in `.previous_tag`:

  ```bash
  bash /opt/pressline/remote_deploy.sh --rollback
  ```

  After a successful rollback `.previous_tag` is removed, so a second
  `--rollback` does not flip back to the broken release.
- **Any published tag**: `bash /opt/pressline/remote_deploy.sh sha-1a2b3c4`.

A rollback reuses the compose file that CI copied last; compose file changes must
therefore stay compatible with the previous image as well.

### 9.2 Migrations: the expand/contract rule

A rollback starts the previous image against the current database. Every schema
change must therefore be backward compatible for one release:

1. **Expand**: add only (new tables, nullable or defaulted columns, indexes).
   The previous release must keep working on the new schema.
2. **Migrate code**: a later release uses the new structure.
3. **Contract**: drop or rename the old structure only in a release after no
   deployable version needs it any more. A rename is add, copy, later drop.

Alembic itself refuses to `upgrade head` from a database revision it does not
know. PressLine therefore runs migrations through `python -m pressline.migrate`:
when the database is at a revision the image's migration scripts do not contain
(it can only come from a newer image), the step logs a warning, skips the upgrade
and exits successfully. `/readyz` likewise accepts "at head" or "at a revision
this image does not know" and only fails when the database is *behind* the
image. Together with the expand/contract rule this makes an image rollback
across a migration work without touching the database.

If a migration ever breaks that rule (for example a contract step shipped too
early), the older image may fail at runtime even though it starts. Options then:

- **Fix forward** (preferred): push a corrected commit.
- **Demo reset** (acceptable here because the demo data is disposable and
  re-seeded every night anyway): recreate the database at the old schema.

  ```bash
  dc down
  docker volume rm pressline_pgdata
  bash /opt/pressline/remote_deploy.sh --rollback
  ```

### 9.3 Nightly demo reset

The `reset` service sleeps until 03:00 Europe/Berlin (daylight saving aware),
then re-seeds the database, clears all simulator faults and restarts the running
batch. The new audit chain starts with a `SYSTEM_RESET` entry; the page footer
tells visitors about the daily reset. Check the last run:

```bash
dc logs --since 24h reset
```

To reset immediately (for example after a visitor left the demo in an odd
state), run the one-shot re-seed and restart the simulator, which also clears
its faults:

```bash
dc run --rm --no-deps migrate python -m pressline.seed --reset
dc restart simulator ingest
```

The restarted simulator continues with higher revolution ids (ADR 0009), so the
restart raises no `DATA_GAP` alarm.

### 9.4 Scheduled production smoke

`.github/workflows/prod-smoke.yml` runs `tests/smoke` against production every
six hours (minute 17) and on demand (**Actions**, **Production smoke**, **Run
workflow**). A failure fails the workflow, and GitHub notifies the repository
owner by email. The suite only reads and logs in; it injects no faults.

### 9.5 Rotating credentials

| What | How |
|---|---|
| Access service token | create a new token, add it to the Access policy, update both `CF_ACCESS_*` secrets, delete the old token |
| Deploy SSH key | new key pair, append the public key to `authorized_keys`, update `DEPLOY_SSH_KEY`, remove the old public key |
| `PRESSLINE_SECRET_KEY` | edit `.env`, `dc up -d`; all sessions end |
| `PRESSLINE_ADMIN_PASSWORD` | edit `.env`, `dc up -d`; the value is applied when the seed creates the admin account, at the latest by the next nightly reset |
| `POSTGRES_PASSWORD` | change it in the database first (`dc exec db psql -U pressline -c "ALTER ROLE pressline PASSWORD '...'"`), then in `.env`, then `dc up -d` |

## 10. Checklist before a live demo

The evening before and again in the morning:

- [ ] Run **Production smoke** manually (Actions, Run workflow); it is green.
- [ ] `https://pressline.asevinc.com/version` shows the intended commit.
- [ ] Log in as `operator`, inject "punch wear", see `STATION_DEVIATION` on the
      dashboard; log in as `qa`, **Verify chain** is green. Clear the faults.
- [ ] On the VM: `dc ps` all healthy, `df -h /` below 70 %,
      `docker stats --no-stream` well below the memory limits.
- [ ] `systemctl status cloudflared` active; the tunnel is **Healthy** in the
      dashboard.
- [ ] The Access service token is not about to expire.
- [ ] Proxmox host and VM stay on: no power-saving schedule, no scheduled
      shutdown, no backup job in "stop" or "suspend" mode during the demo.
- [ ] No merges to `main` shortly before the demo (each one redeploys).
- [ ] Screenshots in the README as a fallback if the home connection fails.

## 11. Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| Browser shows Cloudflare error 1033 | tunnel connector down | `systemctl status cloudflared`, `journalctl -u cloudflared`; `sudo systemctl restart cloudflared` |
| Cloudflare 502 / "Bad gateway" | `web` not listening on 127.0.0.1:8000 | `dc ps`, `dc logs --tail 200 web`, `curl -i http://127.0.0.1:8000/healthz` |
| `/readyz` returns 503 | database unreachable or not at the migration head | `dc logs migrate db`; see 9.2 if a rollback is involved |
| `migrate` exits non-zero, nothing else starts | migration or seed error, wrong `POSTGRES_PASSWORD`, missing env variable | `dc logs migrate`; compare `.env` with `.env.prod.example` |
| Deploy job: `websocket: bad handshake` or HTTP 403 from `cloudflared access` | wrong, expired or unauthorised service token | check the token, its expiry and the Service Auth policy (section 4) |
| Deploy job: `Host key verification failed` | `DEPLOY_KNOWN_HOSTS` wrong, or hostname differs from `DEPLOY_SSH_HOST` | redo section 5 |
| Deploy job: `Permission denied (publickey)` | key not in `/home/deploy/.ssh/authorized_keys`, wrong permissions | check file modes 0700/0600 and ownership |
| `pull access denied`, `denied`, `unauthorized` | GHCR package private, or owner in `.env` not lowercase | section 6.2; check `PRESSLINE_IMAGE_OWNER` |
| `another deploy holds .../.deploy.lock` | a deploy is still running (or hanging) | `ps -ef \| grep remote_deploy`; the lock is released when that process exits |
| `Pool overlaps with other one on this address space` on `up` | the fixed compose subnet `172.30.80.0/24` collides with another network | change subnet, gateway **and** `--forwarded-allow-ips` in `docker-compose.prod.yml` together |
| All visitors share one rate limit, or logs show the gateway IP as client | `--forwarded-allow-ips` does not match the network gateway | `docker network inspect pressline_default --format '{{(index .IPAM.Config 0).Gateway}}'` must print `172.30.80.1` |
| Container restarts repeatedly | crash or out of memory | `docker inspect --format '{{.State.OOMKilled}} {{.RestartCount}}' <container>`; `dc logs --tail 200 <service>` |
| Dashboard live chart frozen | ingest disconnected, or the simulated press tripped into `FAULT` (ejection force >= 1000 N after a long `sticking` fault) | `dc logs --tail 100 ingest`; clear faults in the demo panel, or `dc restart simulator` |
| WebSocket reconnects every few minutes | idle connections closed by Cloudflare | expected occasionally; `live.js` reconnects. Persistent failures: check `web` logs |
| Disk filling up | old images, logs, database growth | `docker system df`; `docker image prune`; `sudo journalctl --vacuum-size=200M`; measurement retention is 7 days |
| Login works locally through an SSH port forward but not over plain HTTP on the LAN | session cookie is `Secure` in production | use `ssh -L 8000:127.0.0.1:8000 pressline` and `http://localhost:8000` (browsers accept secure cookies on localhost) |

For anything else: `dc logs --tail 200` for all services, and the last deploy
run's log in GitHub Actions, which contains the script's output including the
log tail on failure.
