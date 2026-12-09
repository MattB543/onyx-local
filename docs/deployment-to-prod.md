# Deployment to Production (EC2)

Complete guide to deploying code changes to the production EC2 instance running Onyx via Docker Compose.

---

## Prerequisites

| Item | Value |
|------|-------|
| EC2 IP / Host | `<set via PROD_HOST env var>` |
| SSH Key | `<set via SSH_KEY_PATH env var>` |
| SSH User | `<set via SSH_USER env var>` |
| Repo on EC2 | `/home/ec2-user/onyx-local` |
| Compose file | `deployment/docker_compose/docker-compose.prod.yml` |

Services in the stack: `api_server`, `background`, `web_server`, `inference_model_server`, `indexing_model_server`, `nginx`, `relational_db`, `cache`, `index`, `minio`, `certbot`, `code-interpreter`

Before running any SSH commands, set these local shell variables:

```bash
export PROD_HOST="<prod host or ip>"
export SSH_USER="<ssh username>"
export SSH_KEY_PATH="<absolute path to ssh key>"
```

---

## Step 1: Commit and Push (Local Machine)

From your local `onyx-local` repository root:

```bash
git add -A
git commit -m "your commit message"
git push origin main
```

---

## Step 2: SSH In, Pull, and Rebuild (EC2)

```bash
ssh -i "${SSH_KEY_PATH}" "${SSH_USER}@${PROD_HOST}"
```

Once on EC2:

```bash
cd /home/ec2-user/onyx-local
git pull origin main
```

Rebuild and restart all changed services:

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background web_server
```

- `--build` rebuilds images from source (required since we are not using pre-built images).
- `--force-recreate` ensures containers are fully recreated even if the image hash appears unchanged.
- List only the services you changed, or omit service names to rebuild everything.
- `ONYX_VERSION=$(git rev-parse --short HEAD)` stamps containers with the current commit SHA so footer/system version reflects deployed code.

---

## Step 3: Restart nginx (CRITICAL)

**This step is mandatory after rebuilding ANY service.** Nginx caches the internal Docker container IP addresses. When a container is recreated, it gets a new IP, but nginx still points to the old one. This causes `502 Bad Gateway` or `Connection refused` errors.

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

> **Rule of thumb:** If you rebuilt anything, restart nginx. Always. Every time. No exceptions.

---

## Step 4: Verify

Check that all containers are running:

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml ps
```

Check logs for a specific service:

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f api_server --tail=100
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f web_server --tail=100
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f nginx --tail=100
```

Hit the site in a browser and confirm it loads without errors.

---

## Quick One-Liner (Full Deploy)

Run this single SSH command from your local machine to pull, rebuild all application services, and restart nginx in one shot:

```bash
ssh -i "${SSH_KEY_PATH}" "${SSH_USER}@${PROD_HOST}" "cd /home/ec2-user/onyx-local && git pull origin main && ONYX_VERSION=\$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background web_server && docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx"
```

---

## Partial Rebuilds

### Backend only (API + background workers)

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Frontend only (Next.js web server)

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate web_server
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Backend + Frontend

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate api_server background web_server
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Everything (nuclear option)

```bash
ONYX_VERSION=$(git rev-parse --short HEAD) docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build --force-recreate
```

This rebuilds and recreates every service in the stack. Nginx is included so no separate restart is needed.

---

## Changing Environment Variables (bootstrap-env.sh boxes)

On boxes managed by `onyx.service` (FLI/FLF prod-tunnel setups), **never edit `deployment/docker_compose/.env` directly** — it is regenerated from scratch on every service start. `systemctl start/restart onyx.service` runs `bootstrap-env.sh` as an `ExecStartPre`, which rebuilds `.env` from two sources and overwrites the old file:

1. **`deployment/docker_compose/env.config`** — the durable template for all non-secret settings. Put ordinary env vars here (e.g. `LLM_SOCKET_READ_TIMEOUT=500`).
2. **AWS SSM parameters under `/onyx/prod/secrets/`** — secrets, fetched with decryption and appended. On a key collision, the SSM value wins over `env.config`.

So the procedure for any env change is:

```bash
cd /home/ec2-user/onyx/deployment/docker_compose
echo "MY_SETTING=value" >> env.config      # non-secret settings
sudo systemctl restart onyx.service        # regenerates .env + recreates changed containers
```

Verify it reached the running container (not just the file):

```bash
grep MY_SETTING .env
docker exec onyx-stack-api_server-1 env | grep MY_SETTING
```

Notes:
- Secrets go in SSM (`aws ssm put-parameter --name /onyx/prod/secrets/MY_SECRET ...`), not `env.config`. Note the EC2 instance role can *read* but not *write* SSM, so put-parameter must run from an admin credential; if that's blocked, a non-secret-sensitive value can live in `env.config` (chmod 600) as a fallback.
- A plain `docker compose restart` does not re-read `.env` — containers must be recreated, which the systemd unit's `up -d` does automatically when the env differs.
- This bit us on 2026-08-03: `LLM_SOCKET_READ_TIMEOUT=500` appended to `.env` silently vanished on restart and the container kept running with the 60s default.

---

## Upgrading a tunnel box past the Vespa removal

Applies to boxes that run `docker-compose.prod-tunnel.yml` through `onyx.service` (project `onyx-stack`). Upstream removed Vespa. The backend now talks to OpenSearch only, and the tunnel compose starts an `opensearch` service in place of the Vespa `index` service.

The search index starts empty. Connectors must be re-run to fill it. Migrating the existing index data is a separate decision and is not part of these steps.

Do the steps in order.

1. **Back up Postgres.** The new images run database migrations on start.

   ```bash
   docker exec onyx-stack-relational_db-1 pg_dump -U postgres -Fc postgres > ~/onyx-pre-opensearch-$(date +%F).dump
   ls -lh ~/onyx-pre-opensearch-*.dump    # must not be empty
   ```

2. **Check the host sysctl.** OpenSearch needs `vm.max_map_count` of 262144 or more. The compose file does not set it, so the host must.

   ```bash
   sysctl vm.max_map_count
   # Only if the value is below 262144:
   echo 'vm.max_map_count=262144' | sudo tee /etc/sysctl.d/99-opensearch.conf
   sudo sysctl --system
   ```

3. **Create the SSM parameter (an admin does this).** The EC2 role can read SSM but cannot write it. Use the same region, type and key as the other parameters under the prefix.

   ```bash
   aws ssm put-parameter --region us-east-2 --type SecureString \
     --name /onyx/prod/secrets/OPENSEARCH_ADMIN_PASSWORD --value '<password>'
   ```

   - The password needs 8 or more characters, with an uppercase letter, a lowercase letter, a digit and a special character. OpenSearch does not start with a weaker one.
   - Create it before the first start. OpenSearch reads the password only when its data volume is empty. A later change of the parameter does not change the password, and the backend can then no longer log in.
   - Without the parameter, the stack still starts, with upstream's public default password. Port 9200 is not published on the host.

4. **Check `env.config`.** The three `ONYX_*_IMAGE` values must name images built from the synced code. No OpenSearch setting is needed. Telemetry is now off by default (`DISABLE_TELEMETRY=true` in the compose file).

5. **Pull the code.**

   ```bash
   cd /home/ec2-user/onyx
   git pull origin main
   ```

6. **Pull the new third-party images (optional).** This keeps the restart short. The unit's start timeout is 10 minutes.

   ```bash
   cd /home/ec2-user/onyx/deployment/docker_compose
   docker compose -f docker-compose.prod-tunnel.yml -p onyx-stack pull opensearch nginx code-interpreter
   ```

7. **Restart.**

   ```bash
   sudo systemctl restart onyx.service
   ```

   This regenerates `.env`, removes the old `index` (Vespa) container and creates the volume `onyx-stack_opensearch-data`.

8. **Check.**

   ```bash
   cd /home/ec2-user/onyx/deployment/docker_compose
   docker compose -f docker-compose.prod-tunnel.yml -p onyx-stack ps     # opensearch is up, no index service
   grep -c '^OPENSEARCH_ADMIN_PASSWORD=' .env                           # 1
   docker exec onyx-stack-api_server-1 env | grep -E '^(OPENSEARCH_HOST|DISABLE_TELEMETRY)='
   docker exec onyx-stack-opensearch-1 sh -c 'curl -sk -u "admin:$OPENSEARCH_INITIAL_ADMIN_PASSWORD" "https://localhost:9200/_cluster/health?pretty"'
   docker logs onyx-stack-api_server-1 --tail 100
   free -h
   ```

   - The cluster status is `green` or `yellow`.
   - The API server log shows the migrations and then a normal start, with no OpenSearch connection or login errors.
   - OpenSearch holds a 2 GB heap from the start. Its memory use grows with the index.
   - The site loads through the tunnel. Search returns nothing until the connectors have run again.

9. **Re-run the connectors** from the admin panel, and watch the indexing attempts finish.

The old volume `onyx-stack_vespa_volume` is no longer mounted. Nothing deletes it. It stays on disk until someone removes it by hand (`docker volume rm onyx-stack_vespa_volume`).

---

## Troubleshooting

### "Backend unavailable" or 502 errors after deploy

**Cause:** Nginx is still pointing to a stale container IP.

**Fix:**

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

### Container IP mismatch after rebuild

Same root cause as above. Whenever Docker recreates a container, it may assign a new internal IP. Nginx resolves service names to IPs at startup and caches them.

**Fix:** Restart nginx (see above).

### Redirect loops

**Cause:** Stale cookies or cached redirects, sometimes combined with nginx holding stale IPs.

**Fix:**
1. Restart nginx.
2. Clear browser cookies for the site (or use an incognito window).
3. If the issue persists, check nginx logs for clues:

```bash
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs nginx --tail=200
```

### Checking logs for each service

```bash
# Live tail (Ctrl+C to stop)
docker compose -f deployment/docker_compose/docker-compose.prod.yml logs -f <service_name> --tail=100

# Common services to check:
#   api_server    - backend API
#   background    - background workers / tasks
#   web_server    - Next.js frontend
#   nginx         - reverse proxy
#   relational_db - PostgreSQL
```

### Running SQL against the database

Exec into the PostgreSQL container and open psql:

```bash
docker exec -it onyx-local-relational_db-1 psql -U postgres -d postgres
```

If the container name differs, find it first:

```bash
docker ps --filter "name=relational_db" --format "{{.Names}}"
```

Then use that name with `docker exec -it <name> psql -U postgres -d postgres`.

Useful queries:

```sql
-- List all tables
\dt

-- Check alembic migration version
SELECT * FROM alembic_version;

-- Exit psql
\q
```

### Docker buildx version issue

**Symptom:** Build fails with errors related to `docker buildx` or the builder not being found.

**Fix:** Ensure the buildx plugin is installed and the default builder is set:

```bash
# Check current buildx version
docker buildx version

# If outdated (needs 0.17.0+ for Docker Compose v5), update it:
# For ARM64 (m7g instances):
sudo curl -L https://github.com/docker/buildx/releases/download/v0.21.1/buildx-v0.21.1.linux-arm64 -o /usr/libexec/docker/cli-plugins/docker-buildx
sudo chmod +x /usr/libexec/docker/cli-plugins/docker-buildx

# For x86_64 instances:
# sudo curl -L https://github.com/docker/buildx/releases/download/v0.21.1/buildx-v0.21.1.linux-amd64 -o /usr/libexec/docker/cli-plugins/docker-buildx
# sudo chmod +x /usr/libexec/docker/cli-plugins/docker-buildx

# Verify
docker buildx version
```

### Container won't start / port conflicts

```bash
# See what is using a port
docker ps --format "table {{.Names}}\t{{.Ports}}"

# Force remove a stuck container
docker compose -f deployment/docker_compose/docker-compose.prod.yml rm -f <service_name>

# Then bring it back up
docker compose -f deployment/docker_compose/docker-compose.prod.yml up -d --build <service_name>
docker compose -f deployment/docker_compose/docker-compose.prod.yml restart nginx
```

---

## Summary Checklist

```
[ ] Code committed and pushed to origin/main
[ ] SSH into EC2
[ ] git pull origin main
[ ] docker compose up -d --build --force-recreate <services>
[ ] docker compose restart nginx    <-- DO NOT SKIP
[ ] Verify site loads in browser
[ ] Check logs if anything looks off
```
