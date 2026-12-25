# Restoring toolassisted.run from a Swiss Backup snapshot

Everything needed lives in encrypted Infomaniak Swiss Backup rclone remotes
(`sitecrypt:` -> `swissbackup:site-backups-enc`, `discoursecrypt:` ->
`swissbackup:discourse-backups-enc`, `corpuscrypt:` ->
`swissbackup:corpus-backups-enc`). Keep the rclone
crypt passwords / `rclone.conf` safely stored offline in the operator's
password manager; without them the encrypted snapshots cannot be decrypted.

A fresh Ubuntu 24.04 LTS VPS plus one day's snapshot restores the whole site.

## 1. Fetch and verify the newest snapshot

    rclone copy sitecrypt:archive-<DAY>.bundle .
    rclone copy sitecrypt:website-<DAY>.bundle .
    rclone copy sitecrypt:state-<DAY>.tar.gz .
    rclone copy discoursecrypt:<newest>.tar.gz .
    rclone copy corpuscrypt:tasvideos-<DAY>.bundle .   # optional (Mondays)

Verify integrity before restoring:

    tar -tzf state-<DAY>.tar.gz >/dev/null

## 2. Restore state, repos, and services

1. **State first**: `sudo tar -xzf state-<DAY>.tar.gz -C /` restores
   `/opt/archivist` keys (`deploy_key`, `website_deploy_key`, backup keys) and
   operational files (`visits.json`, `notify-spool.json`, `claims.json`),
   `/etc/archivist.env`, `/home/ubuntu/.ssh/authorized_keys`, the systemd
   unit, nginx vhosts/snippets/certs, Let's Encrypt certificates, cron files,
   managed `/usr/local/bin/*` scripts, and `/var/discourse/containers/app.yml`.
2. **Service user & repos**: ensure the `archivist` user exists, clone the
   bundles:
   `git clone archive-<DAY>.bundle /opt/archivist/archive` and
   `git clone website-<DAY>.bundle /opt/archivist/website`, repoint both
   `origin` remotes at GitHub, and set ownership
   (`sudo chown -R archivist: /opt/archivist/archive /opt/archivist/visits.json /opt/archivist/notify-spool.json`).
   Run `sudo /usr/local/bin/tar-site-sync` — it installs hash-locked Python
   dependencies (`requirements-lock.txt`, including `waitress`), deploys
   `archivist/` modules and templates, tests and reloads nginx, starts
   `archivist`, and verifies `http://127.0.0.1:8100/api/health`.
3. **nginx**: `sudo apt install -y nginx`, symlink
   `/etc/nginx/sites-available/{toolassisted.conf,forum.conf}` into
   `/etc/nginx/sites-enabled/`, run `sudo /usr/local/bin/cloudflare-realip`,
   then `sudo nginx -t && sudo systemctl reload nginx`.
4. **Discourse**: standard install (`git clone
   https://github.com/discourse/discourse_docker /var/discourse`), the
   restored `app.yml` in place, `./launcher rebuild app`, then restore the
   dump from the admin panel or `discourse restore <file>` inside the
   container (put it in `shared/standalone/backups/default/` first).
5. **DNS & SSH host key**: point `toolassisted.run`, `www`, and `forum` A
   records at the new machine (GitHub Pages remains the hot standby
   throughout). Update the `VPS_KNOWN_HOSTS` repository secret (or pinned key
   in `.github/workflows/deploy.yml`) with the new VPS's ed25519 host key.

The GitHub repos (`archive`, `website`, `tasvideos-dumps` mirror) are the
primary copies; these bundles exist so that a snapshot alone suffices even if
GitHub is unreachable.

## 3. Cloudflare Authenticated Origin Pulls (mTLS)

Authenticated Origin Pulls is enabled on both HTTPS vhosts (`toolassisted.conf`
and `forum.conf` include `snippets/cloudflare-aop.conf`), rejecting all direct
HTTPS requests that bypass Cloudflare's edge and WAF. On a fresh host without
`/etc/nginx/certs/cloudflare-aop.pem` and `/etc/nginx/snippets/cloudflare-aop.conf`
from the state backup, reinstall them before reloading nginx:

    sudo install -d -m 755 /etc/nginx/certs && \
    sudo curl -fsSL https://developers.cloudflare.com/ssl/static/authenticated_origin_pull_ca.pem \
      -o /etc/nginx/certs/cloudflare-aop.pem && \
    sudo chmod 644 /etc/nginx/certs/cloudflare-aop.pem && \
    sudo install -m 644 -o root -g root \
      /opt/archivist/website/infra/nginx/cloudflare-aop.conf.example \
      /etc/nginx/snippets/cloudflare-aop.conf

Verify that **SSL/TLS -> Origin Server -> Authenticated Origin Pulls (Global)**
is ON in Cloudflare, `https://toolassisted.run/` succeeds via Cloudflare, and a
direct `curl --resolve toolassisted.run:443:179.237.98.196 https://toolassisted.run/`
is rejected with HTTP 400 ("No required SSL certificate was sent").
