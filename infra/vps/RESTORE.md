# Disaster Recovery, Failover, and Restore Runbook

Everything needed to rebuild `toolassisted.run` and `forum.toolassisted.run` on
a fresh Ubuntu 24.04 LTS VPS lives in encrypted Infomaniak Swiss Backup rclone
remotes:

- `sitecrypt:` -> `swissbackup:site-backups-enc` (daily `archive`, `website`, `state`, 30d retention)
- `discoursecrypt:` -> `swissbackup:discourse-backups-enc` (daily Discourse dumps, 30d retention)
- `corpuscrypt:` -> `swissbackup:corpus-backups-enc` (Monday TASVideos corpus, 21d retention)

> **Offline Key Escrow (Critical):** Without root's `rclone.conf` (Swift
> credentials + crypt passwords), encrypted backups cannot be decrypted. Keep an
> offline copy of `/root/.config/rclone/rclone.conf`, the `VPS_SYNC_KEY` SSH key,
> and Cloudflare/DNS recovery access in the primary operator's password manager
> AND in a sealed escrow copy held by at least one trusted Committee officer so
> recovery never depends on a single person.

---

## 1. Emergency Hot-Standby Failover to GitHub Pages (Read-Only Site)

If the VPS is down or unreachable and you need `toolassisted.run` serving pages
immediately (within ~2 minutes) while repairing or rebuilding the server:

1. **In Cloudflare DNS** for `toolassisted.run` (proxied / orange cloud):
   - Point apex `A` records at GitHub Pages: `185.199.108.153`, `185.199.109.153`, `185.199.110.153`, `185.199.111.153` (and `www` `CNAME` to `toolassisted-run.github.io`).
   - Leave `forum` pointing at the VPS (or remove/pause it during maintenance) and leave all mail records (`MX`/`SPF`/`DKIM`) untouched.
2. **Prevent Cloudflare HTTP 526 (Expired Pages Custom Cert):**
   - While DNS points at the VPS, GitHub Pages cannot renew its 90-day Let's
     Encrypt certificate for `toolassisted.run`. If more than 90 days have
     passed since the last failover, Cloudflare's **Full (strict)** SSL mode
     will return **HTTP 526 Invalid SSL Certificate** when pointed at Pages.
   - Immediately set Cloudflare **SSL/TLS -> Overview** from **Full (strict)**
     to **Full** (still encrypted end-to-end, without rejecting GitHub's expired
     leaf cert).
   - Visit **GitHub Repo Settings -> Pages -> Enforce HTTPS** (or wait ~15-60
     minutes for GitHub Pages to re-issue the custom-domain certificate over
     HTTP-01). Once GitHub shows a valid certificate, switch Cloudflare SSL mode
     back to **Full (strict)**.
3. Visitors can browse the entire static archive immediately; the client displays
   the read-only offline notice when `/api/me` cannot reach the archivist.

---

## 2. Full Fresh-VPS Restore (Ubuntu 24.04 LTS)

Follow these steps in order. Every step is ordered so no directory, user,
package, or nginx include is missing when the next step runs.

### Step 2.1: Install Base Packages and Configure Rclone

```bash
sudo apt-get update
sudo apt-get install -y nginx certbot python3-certbot-nginx rclone docker.io git curl jq python3-pip
sudo systemctl enable --now docker
sudo rm -f /etc/nginx/sites-enabled/default
sudo install -d -m 700 /root/.config/rclone
# Copy your offline rclone.conf into /root/.config/rclone/rclone.conf (chmod 600)
sudo chmod 600 /root/.config/rclone/rclone.conf
sudo rclone lsd sitecrypt:
```

Optional Docker log rotation (prevents container logs from filling disk):

```bash
sudo install -m 644 /dev/stdin /etc/docker/daemon.json <<'EOF'
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "50m", "max-file": "3" }
}
EOF
sudo systemctl restart docker
```

### Step 2.2: Fetch and Verify the Newest Encrypted Snapshot

```bash
mkdir -p /var/tmp/restore && cd /var/tmp/restore
DAY=$(sudo rclone lsf sitecrypt: --include 'state-*.tar.gz' | sort | tail -1 | sed -E 's/^state-(.*)\.tar\.gz$/\1/')
echo "Restoring snapshot DAY=$DAY"
sudo rclone copy "sitecrypt:archive-${DAY}.bundle" .
sudo rclone copy "sitecrypt:website-${DAY}.bundle" .
sudo rclone copy "sitecrypt:state-${DAY}.tar.gz" .
DISC_DUMP=$(sudo rclone lsf discoursecrypt: --include '*.tar.gz' | sort | tail -1)
sudo rclone copy "discoursecrypt:${DISC_DUMP}" .
# Optional Monday TASVideos import corpus (~2.3 GB):
CORPUS=$(sudo rclone lsf corpuscrypt: --include 'tasvideos-*.bundle' | sort | tail -1 || true)
[ -n "$CORPUS" ] && sudo rclone copy "corpuscrypt:${CORPUS}" .

# Verify tarball integrity before extracting anything.
sudo tar -tzf "state-${DAY}.tar.gz" >/dev/null
```

### Step 2.3: Create Users, Directories, and Clone Discourse Base FIRST

Create the `archivist` service account, state/webroot directories, and clone
`discourse_docker` **before** extracting `state-<DAY>.tar.gz` (otherwise
`app.yml` already sitting inside `/var/discourse` makes `git clone` fail):

```bash
id archivist >/dev/null 2>&1 || sudo useradd --system --home-dir /var/lib/archivist --create-home --shell /usr/sbin/nologin archivist
sudo install -d -m 755 -o root -g root /opt/archivist /var/www/certbot /etc/nginx/certs
sudo install -d -m 755 -o archivist -g archivist /opt/archivist/site /opt/archivist/state /opt/archivist/.cache
sudo git clone https://github.com/discourse/discourse_docker.git /var/discourse
```

### Step 2.4: Extract Host State Tarball and Fix Ownership

```bash
sudo tar -xzf "state-${DAY}.tar.gz" -C /
sudo chmod 600 /etc/archivist.env /opt/archivist/deploy_key
sudo chown root:root /etc/archivist.env
[ -f /opt/archivist/website_deploy_key ] && sudo chmod 600 /opt/archivist/website_deploy_key
sudo chown archivist:archivist /opt/archivist/deploy_key /opt/archivist/deploy_key.pub
sudo chown -R archivist:archivist /opt/archivist/state /opt/archivist/site /opt/archivist/.cache
for f in /opt/archivist/visits.json /opt/archivist/visits.json.bak /opt/archivist/notify-spool.json; do
    [ -e "$f" ] && sudo chown archivist:archivist "$f"
done
```

### Step 2.5: Restore Git Repositories from Verified Bundles

```bash
sudo git clone "website-${DAY}.bundle" /opt/archivist/website
sudo git -C /opt/archivist/website remote set-url origin git@github.com:ToolAssisted-run/website.git

sudo -u archivist git clone "archive-${DAY}.bundle" /opt/archivist/archive
sudo -u archivist git -C /opt/archivist/archive remote set-url origin git@github.com:ToolAssisted-run/archive.git

if [ -n "${CORPUS:-}" ] && [ -f "$CORPUS" ]; then
    sudo -u archivist git clone "$CORPUS" /opt/archivist/tasvideos-dumps
fi
```

### Step 2.6: Enable Nginx, Cloudflare AOP, Systemd Units, and Sync

```bash
# Ensure Cloudflare AOP CA + snippet exist before nginx -t.
if [ ! -f /etc/nginx/certs/cloudflare-aop.pem ]; then
    sudo curl -fsSL https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem \
        -o /etc/nginx/certs/cloudflare-aop.pem
    sudo chmod 644 /etc/nginx/certs/cloudflare-aop.pem
fi
if [ ! -f /etc/nginx/snippets/cloudflare-aop.conf ]; then
    sudo install -m 644 -o root -g root \
        /opt/archivist/website/infra/nginx/cloudflare-aop.conf.example \
        /etc/nginx/snippets/cloudflare-aop.conf
fi

# Enable vhosts, fetch current Cloudflare edge IP ranges, install ops configs.
sudo ln -sf /etc/nginx/sites-available/toolassisted.conf /etc/nginx/sites-enabled/toolassisted.conf
sudo ln -sf /etc/nginx/sites-available/forum.conf /etc/nginx/sites-enabled/forum.conf
sudo install -m 644 -o root -g root /opt/archivist/website/infra/vps/archivist.service /etc/systemd/system/archivist.service
sudo install -m 644 -o root -g root /opt/archivist/website/infra/vps/logrotate-toolassisted /etc/logrotate.d/toolassisted
sudo install -d -m 755 /etc/systemd/journald.conf.d
sudo install -m 644 -o root -g root /opt/archivist/website/infra/vps/journald-toolassisted.conf /etc/systemd/journald.conf.d/toolassisted.conf
for cf in site-backup-ship discourse-backup-ship cloudflare-realip tar-health-monitor; do
    [ -f "/etc/cron.d/$cf" ] || sudo install -m 644 -o root -g root "/opt/archivist/website/infra/vps/${cf}.cron" "/etc/cron.d/$cf"
done
sudo systemctl restart systemd-journald
sudo systemctl daemon-reload
sudo systemctl enable archivist

sudo /usr/local/bin/cloudflare-realip
sudo nginx -t && sudo systemctl enable --now nginx

# Install hash-locked Python packages, deploy archivist modules, pull archive
# as archivist, start archivist, and verify http://127.0.0.1:8100/api/health.
sudo /usr/local/bin/tar-site-sync
```

Ensure Certbot uses `--webroot -w /var/www/certbot` (so renewals succeed on
both ports 80 and 443 even behind Cloudflare "Always Use HTTPS"):

```bash
sudo certbot renew --dry-run
```

### Step 2.7: Rebuild and Restore Discourse + Bump `topics_id_seq`

```bash
cd /var/discourse
sudo ./launcher rebuild app
sudo install -d -m 755 /var/discourse/shared/standalone/backups/default
sudo cp "/var/tmp/restore/${DISC_DUMP}" /var/discourse/shared/standalone/backups/default/
sudo ./launcher enter app bash -lc "discourse enable_restore && discourse restore '${DISC_DUMP}'"
```

**Prevent Discourse Topic ID Collisions (RPO Gap Safety):**
Because Discourse dumps run daily at 03:3x UTC while the Git archive may contain
newer runs submitted after the dump (up to 24h newer), **always** advance
PostgreSQL's `topics_id_seq` past the highest `forum_topic` ID present in
`/opt/archivist/archive` before opening the site to writes:

```bash
MAX_ARCHIVE_TOPIC=$(python3 - <<'PY'
import json, pathlib
mx = 0
for p in pathlib.Path('/opt/archivist/archive/games').rglob('run.json'):
    try:
        tid = int(json.loads(p.read_text()).get('forum_topic') or 0)
        if tid > mx:
            mx = tid
    except Exception:
        pass
print(mx)
PY
)
echo "Highest forum_topic in archive: $MAX_ARCHIVE_TOPIC"
if [ "$MAX_ARCHIVE_TOPIC" -gt 0 ]; then
    sudo /var/discourse/launcher enter app bash -lc \
      "su - postgres -c \"psql discourse -c \\\"SELECT setval('topics_id_seq', GREATEST((SELECT last_value FROM topics_id_seq), $((MAX_ARCHIVE_TOPIC + 50))), true);\\\"\""
fi
```

### Step 2.8: Verify Health, Update CI Host Key, and Cut Over DNS

```bash
sudo /usr/local/bin/tar-health-monitor --verbose --no-alert
ssh-keyscan -t ed25519 127.0.0.1 | awk '{print "<NEW_VPS_IP>", $2, $3}'
```

1. Update GitHub repo secret `VPS_KNOWN_HOSTS` (and variable `VPS_HOST` if IP changed).
2. Point Cloudflare `A` records for `toolassisted.run`, `www`, and `forum` to the new VPS (proxied / orange cloud) and set SSL mode to **Full (strict)**.
3. Verify `https://toolassisted.run/`, `https://forum.toolassisted.run/`, and login/SSO end-to-end.
4. Remove `/var/tmp/restore` once verified.

---

## 3. Failback & Split-Brain Prevention (Old VPS Recovery)

If the primary VPS suffered an outage and you failed over to GitHub Pages (or a
replacement VPS), prevent split-brain archive divergence or duplicate Discord
announcements before bringing the old VPS back online:

1. **Before repointing DNS back to a recovered VPS**, SSH in and stop the
   archivist first: `sudo systemctl stop archivist`.
2. **Check for unpushed commits** in `/opt/archivist/archive` as `archivist`:
   `sudo -u archivist git -C /opt/archivist/archive status` and
   `sudo -u archivist git -C /opt/archivist/archive log origin/main..HEAD --oneline`.
   Reconcile or push any valid unpushed commits (never force-push).
3. **Inspect `/opt/archivist/state/notify-spool.json`** (and legacy
   `/opt/archivist/notify-spool.json`): clear stale entries from before the
   outage if those runs were already announced.
4. Run `sudo /usr/local/bin/tar-site-sync` and
   `sudo /usr/local/bin/tar-health-monitor --verbose --no-alert`.
5. Repoint Cloudflare `A` records back to the VPS and confirm Cloudflare SSL
   mode is **Full (strict)** and Authenticated Origin Pulls (Global) is **ON**.

---

## 4. Cloudflare Authenticated Origin Pulls (mTLS) & Break-Glass Disable

Authenticated Origin Pulls is enabled on both HTTPS vhosts (`toolassisted.conf`
and `forum.conf` include `snippets/cloudflare-aop.conf`), rejecting direct HTTPS
connections that bypass Cloudflare's edge and WAF.

- **Normal verification:** `https://toolassisted.run/` succeeds via Cloudflare,
  while `curl --resolve toolassisted.run:443:<VPS_IP> https://toolassisted.run/`
  returns HTTP 400 (`No required SSL certificate was sent`).
- **Break-glass disable (only if you must gray-cloud Cloudflare / serve direct
  origin traffic):** temporarily replace `/etc/nginx/snippets/cloudflare-aop.conf`
  with `ssl_verify_client off;` and run `sudo nginx -t && sudo systemctl reload nginx`.
  Restore `cloudflare-aop.conf.example` and reload nginx as soon as Cloudflare
  proxy (orange cloud) is re-enabled.
- **CA Expiry:** Cloudflare's Global AOP CA expires **Nov 1, 2029**. The daily
  `tar-health-monitor` alerts 90 days before expiry so the CA bundle can be
  rotated well in advance.
